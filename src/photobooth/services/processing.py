import logging
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from queue import Empty, Full, Queue
from threading import Event as threadingEvent
from threading import Lock, Thread
from uuid import UUID

from statemachine import Event, State

from ..appconfig import appconfig
from ..database.models import Mediaitem
from ..plugins import pm as pluggy_pm
from ..utils.exceptions import ProcessMachineOccupiedError, UserInputNotRequestedError
from .acquisition import AcquisitionService
from .base import BaseService
from .collection import MediacollectionService
from .config.action_ids import ActionType, UnknownActionError
from .config.config_id import ConfigId
from .config.groups.actions import MultiImageJobControl
from .information import InformationService
from .processor.animation import JobModelAnimation
from .processor.base import JobModelBase
from .processor.collage import JobModelCollage
from .processor.image import JobModelImage
from .processor.machine.processingmachine import ProcessingMachine, userEvents
from .processor.models import Capture
from .processor.multicamera import JobModelMulticamera
from .processor.video import JobModelVideo
from .sse import sse_service
from .sse.sse_ import Client, SseEventProcessStateinfo, SseEventTranslateableFrontendNotification

logger = logging.getLogger(__name__)


JobModelType = JobModelImage | JobModelCollage | JobModelAnimation | JobModelVideo | JobModelMulticamera
ACTION_TO_MODEL: Mapping[ActionType, type[JobModelType]] = {
    "image": JobModelImage,
    "collage": JobModelCollage,
    "animation": JobModelAnimation,
    "video": JobModelVideo,
    "multicamera": JobModelMulticamera,
}


class DbListenter:
    def __init__(self, mediacollection_service: MediacollectionService):
        self._mediacollection_service = mediacollection_service

    def on_exit_state(self, source: State, target: State, model: JobModelBase):
        if source.id == ProcessingMachine.completed.id:
            if model._result_mediaitems:
                logger.info(f"add {len(model._result_mediaitems)} results to db")

                for items in model._result_mediaitems:
                    self._mediacollection_service.add_item(items)  # and to the db.


class PluginEventHooks:
    def __init__(self):
        # https://python-statemachine.readthedocs.io/en/latest/actions.html#ordering
        pass

    def before_transition(self, source: State, target: State, event: Event, model: JobModelBase):
        pluggy_pm.hook.sm_before_transition(
            source=source, target=target, event=event, mediaitem_type=model._media_type, mediaitem=self._get_present_mediaitem(model)
        )

    def on_exit_state(self, source: State, target: State, event: Event, model: JobModelBase):
        pluggy_pm.hook.sm_on_exit_state(
            source=source, target=target, event=event, mediaitem_type=model._media_type, mediaitem=self._get_present_mediaitem(model)
        )

    def on_transition(self, source: State, target: State, event: Event, model: JobModelBase):
        pluggy_pm.hook.sm_on_transition(
            source=source, target=target, event=event, mediaitem_type=model._media_type, mediaitem=self._get_present_mediaitem(model)
        )

    def on_enter_state(self, source: State, target: State, event: Event, model: JobModelBase):
        pluggy_pm.hook.sm_on_enter_state(
            source=source, target=target, event=event, mediaitem_type=model._media_type, mediaitem=self._get_present_mediaitem(model)
        )

    def after_transition(self, source: State, target: State, event: Event, model: JobModelBase):
        pluggy_pm.hook.sm_after_transition(
            source=source, target=target, event=event, mediaitem_type=model._media_type, mediaitem=self._get_present_mediaitem(model)
        )

    @staticmethod
    def _get_present_mediaitem(model: JobModelBase) -> Mediaitem | None:
        if model._present_mediaitem_id is None or not model._result_mediaitems:
            return None

        return next((item for item in model._result_mediaitems if item.id == model._present_mediaitem_id), None)


class FrontendNotifierEventHooks:
    emit_before_transition_to_target = (ProcessingMachine.completed,)  # emit before processing to allow UI show processing on target=completed

    def before_transition(self, source: State, target: State, model: JobModelType):
        if target in self.emit_before_transition_to_target:
            # logger.info(f"send frontend notification {source=} {target=}") # might uncomment during debugging only
            sse_service.dispatch_event(SseEventProcessStateinfo(source=source.id, target=target.id, jobmodel=model.export()))

    def after_transition(self, source: State, target: State, model: JobModelType):
        if target not in self.emit_before_transition_to_target:
            # logger.info(f"send frontend notification {source=} {target=}") # might uncomment during debugging only
            sse_service.dispatch_event(SseEventProcessStateinfo(source=source.id, target=target.id, jobmodel=model.export()))


class ProcessingService(BaseService):
    _STOP_JOB_TIMEOUT = 30  # seconds to wait for a running job when the service is stopped

    def __init__(
        self,
        acquisition_service: AcquisitionService,
        mediacollection_service: MediacollectionService,
        information_service: InformationService,
    ):
        super().__init__()

        self._acquisition_service: AcquisitionService = acquisition_service
        self._mediacollection_service: MediacollectionService = mediacollection_service
        self._information_service: InformationService = information_service

        self._job_lock = Lock()
        self._workflow_jobmodel: JobModelType | None = None
        self._process_thread: Thread | None = None

        # external commands (next/reject/abort) can be sent from frontend api endpoints or gpio.
        # once a cmd is required, the user answer is queued and read by the job processor to continue as requested
        self._external_cmd_queue: Queue[userEvents] = Queue(maxsize=1)
        self._external_cmd_required: threadingEvent = threadingEvent()

        # set while the service is stopped, so jobs abort instead of waiting or taking more captures
        self._stop_requested: threadingEvent = threadingEvent()

    def start(self):
        super().start()
        self._stop_requested.clear()
        super().started()

    def stop(self):
        super().stop()
        self._abort_running_job()
        super().stopped()

    def _abort_running_job(self):
        """abort a running job and wait until it is finished, so other services can be stopped safely afterwards."""
        self._stop_requested.set()

        thread = self._process_thread
        if thread is None or not thread.is_alive():
            return

        logger.info("the service is stopped, abort the running job")

        # wake up the job, whether it waits for the countdown or for user input
        if jobmodel := self._workflow_jobmodel:
            jobmodel.cancel_countdown()

        try:
            self.abort_process()
        except UserInputNotRequestedError:
            pass

        thread.join(timeout=self._STOP_JOB_TIMEOUT)
        if thread.is_alive():
            logger.warning(f"the job did not finish within {self._STOP_JOB_TIMEOUT}s")

    def is_occupied(self) -> bool:
        return self._job_lock.locked()

    @contextmanager
    def reserved(self) -> Generator[None, None, None]:
        """no job can start meanwhile, for tools which need the camera outside of a job"""
        if not self._job_lock.acquire(blocking=False):
            raise ProcessMachineOccupiedError("the photobooth is busy")

        try:
            yield
        finally:
            self._job_lock.release()

    def is_user_input_requested(self) -> bool:
        """if queue is initialized on _external_cmd_queue, a user request is waited for."""
        return self._external_cmd_required.is_set()

    def _request_user_input(self, timeout: float) -> userEvents:
        # reset queue to new instance to ensure there is nothing old in there for whatever reason...
        self._external_cmd_queue = Queue(1)

        # inform external functions that they should send an event now to the queue
        self._external_cmd_required.set()

        try:
            # checked after requesting input, so a stop() at any time either is seen here or sends abort to the queue
            if self._stop_requested.is_set():
                return "abort"

            event = self._external_cmd_queue.get(block=True, timeout=timeout)
            logger.debug(f"user chose {event}")
        except Empty:
            logger.info(f"no user input within {timeout}s so assume to continue next")
            event = "next"
        finally:
            # clear the event so external callers know user input is no longer requested (including after timeout)
            self._external_cmd_required.clear()

        return event

    def _process_fun(self):
        try:
            assert self._workflow_jobmodel
            assert ProcessingMachine.start in self._workflow_jobmodel._status_sm.configuration
            while True:
                current_state = next(iter(self._workflow_jobmodel._status_sm.configuration))

                if current_state == ProcessingMachine.finished:
                    break

                if current_state == ProcessingMachine.approval:
                    assert isinstance(self._workflow_jobmodel._configuration_set.jobcontrol, MultiImageJobControl)

                    event = self._request_user_input(timeout=self._workflow_jobmodel._configuration_set.jobcontrol.approve_autoconfirm_timeout)

                elif current_state == ProcessingMachine.capture and isinstance(self._workflow_jobmodel, JobModelVideo):
                    event = self._request_user_input(timeout=self._workflow_jobmodel._configuration_set.processing.video_duration)
                    event = event if event != "reject" else "next"  # force next if reject because reject is not an allowed transition
                else:
                    if current_state == ProcessingMachine.counting:
                        self._workflow_jobmodel.wait_countdown_finished()  # cut short if the service is stopped

                    # if stopping, do not take (more) captures. A job that has all its captures is finished, so no photo is lost.
                    stop_here = self._stop_requested.is_set() and current_state in (ProcessingMachine.start, ProcessingMachine.counting)
                    event = "abort" if stop_here else "next"

                self._workflow_jobmodel._status_sm.send(event)

                if event == "abort":
                    self._workflow_jobmodel.discard_captures()

        except Exception as exc:
            logger.error(f"the job failed, error: {exc}", exc_info=exc)

            # Error processing the job 😔 Please try again. Check the logs if the error is permanent!
            sse_service.dispatch_event(SseEventTranslateableFrontendNotification(color="negative", message_key="processing.job_failed"))
            sse_service.dispatch_event(SseEventProcessStateinfo(source=None, target=None, jobmodel=None))

        finally:
            if self._workflow_jobmodel:
                self._workflow_jobmodel.close()
            self._workflow_jobmodel = None
            self._job_lock.release()

    def initial_emit(self, client: Client | None = None):
        # A reconnecting client may have missed the end of a job.
        jobmodel = self._workflow_jobmodel
        if jobmodel is None:
            sse_service.dispatch_event(SseEventProcessStateinfo(source=None, target=None, jobmodel=None), client=client)
        else:
            current_state = next(iter(jobmodel._status_sm.configuration))
            sse_service.dispatch_event(
                SseEventProcessStateinfo(source=current_state.id, target=current_state.id, jobmodel=jobmodel.export()),
                client=client,
            )

    def trigger_action(self, action_id: ConfigId):
        action_type, action = appconfig.resolve_action(action_id)
        if action_type == "share":
            raise UnknownActionError(action_id)

        # Reserve the capture before building the model. Once started, the worker releases the lock.
        if not self._job_lock.acquire(blocking=False):
            sse_service.dispatch_event(SseEventTranslateableFrontendNotification(color="negative", message_key="processing.machine_occupied"))
            raise ProcessMachineOccupiedError("bad request, only one request at a time!")

        try:
            jobmodel = ACTION_TO_MODEL[action_type](
                configuration_set=action,
                acquisition_service=self._acquisition_service,
            )
            jobmodel._status_sm.add_listener(FrontendNotifierEventHooks())
            jobmodel._status_sm.add_listener(PluginEventHooks())
            jobmodel._status_sm.add_listener(DbListenter(self._mediacollection_service))

            logger.info(f"trigger {action_type=}, {action_id=}, starting job model: {jobmodel=}")
            self._workflow_jobmodel = jobmodel
            self._process_thread = Thread(name="_processingservice_thread", target=self._process_fun, daemon=True)
            self._process_thread.start()
        except Exception:
            self._workflow_jobmodel = None
            self._process_thread = None
            self._job_lock.release()
            raise

        self._information_service.stats_counter_increment(action_id, action_type)

    def wait_until_job_finished(self):
        if self._process_thread is None:
            raise RuntimeError("no job running currently to wait for")

        self._process_thread.join()

    def get_capture(self, capture_id: UUID) -> Capture:
        if not self._workflow_jobmodel:
            raise RuntimeError("no job ongoing, cannot get capture!")

        flattened_captures_list = [x for xs in self._workflow_jobmodel._capture_sets for x in xs.captures]

        for capture in flattened_captures_list:
            if capture.uuid == capture_id:
                return capture

        raise FileNotFoundError(f"cannot find {capture_id} in capture_set")

    def queue_external_event(self, event: userEvents):
        if not self._external_cmd_required.is_set():
            raise UserInputNotRequestedError("currently no user input is requested!")

        try:
            self._external_cmd_queue.put_nowait(event)
            self._external_cmd_required.clear()
        except Full as exc:
            raise UserInputNotRequestedError("cannot send the command because the queue is full") from exc

    def continue_process(self):
        self.queue_external_event("next")

    def reject_capture(self):
        self.queue_external_event("reject")

    def abort_process(self):
        self.queue_external_event("abort")
