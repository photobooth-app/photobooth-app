import logging
import shutil
from pathlib import Path
from uuid import uuid4

from statemachine import Event

from ... import PATH_CAMERA_ORIGINAL, PATH_PROCESSED
from ...database.models import Mediaitem
from ...utils.exceptions import RecordingFailed
from ...utils.helper import filename_str_time
from ..acquisition import AcquisitionService
from ..config.groups.actions import VideoConfigurationSet
from ..mediaprocessing.processes import process_video
from ..sse import sse_service
from ..sse.sse_ import SseEventTranslateableFrontendNotification
from .base import JobModelBase
from .models import Capture, CaptureSet, UiFrameOverlay

logger = logging.getLogger(__name__)


class JobModelVideo(JobModelBase[VideoConfigurationSet]):
    _media_type = "video"

    def __init__(self, configuration_set: VideoConfigurationSet, acquisition_service: AcquisitionService):
        super().__init__(configuration_set, acquisition_service=acquisition_service)

        self._has_audio = False
        self._recording = False

        # self._validate_job()

    @property
    def total_captures_to_take(self) -> int:
        return 1

    @property
    def captures_definition(self):
        return None

    @property
    def frame_overlay(self) -> UiFrameOverlay | None:
        return None

    @property
    def records_audio(self) -> bool:
        processing = self._configuration_set.processing
        return processing.record_audio and not processing.boomerang  # audio played backwards is of no use

    def close(self):
        # A failed transition may have skipped on_exit_capture.
        if self._recording:
            self._recording = False
            try:
                self._acquisition_service.stop_recording()
            except Exception:
                logger.exception("Could not finish interrupted video")
        self._acquisition_service.release_microphone()

    def on_enter_counting(self):
        self._acquisition_service.thrill_video(with_audio=self.records_audio)

        super().on_enter_counting()

    def on_exit_counting(self):
        super().on_exit_counting()

    def on_enter_capture(self):
        video_file = self._acquisition_service.start_recording(
            video_framerate=self._configuration_set.processing.video_framerate,
            with_audio=self.records_audio,
        )
        self._recording = True
        captureset = CaptureSet([Capture(video_file)])

        # add to tmp collection
        # update model so it knows the latest number of captures and the machine can react accordingly if finished
        self._capture_sets.append(captureset)

    def on_exit_capture(self, event: Event | None = None):
        self._recording = False
        aborted = event == self._status_sm.abort

        try:
            self._has_audio = self._acquisition_service.stop_recording()  # blocks until video is written...
        except RecordingFailed as exc:
            if not aborted:
                self.discard_captures()
                raise  # the job fails
            logger.warning(f"the aborted recording failed anyway: {exc}")

        if aborted:
            logger.info("abort video job, remove recorded temp files")
            self.discard_captures()
            return

        if self.records_audio and not self._has_audio:
            sse_service.dispatch_event(SseEventTranslateableFrontendNotification(color="warning", message_key="processing.audio_missing"))

        logger.info(f"captureset {self._capture_sets} successful")

    def on_enter_approval(self):
        pass

    def on_exit_approval(self, event: Event):
        pass

    def on_enter_completed(self):

        # postprocess each video
        capture_to_process = self._capture_sets[0].captures[0].filepath
        logger.debug(f"recorded to {capture_to_process}")

        original_filenamepath = Path(filename_str_time()).with_suffix(".mp4")

        # very first, move the capture_to_process to originals. if anything later fails, at least we got the file in safe place.
        target_path = Path(PATH_CAMERA_ORIGINAL, original_filenamepath)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        captured_original = Path(shutil.move(str(capture_to_process), str(target_path)))

        mediaitem = Mediaitem(
            id=uuid4(),
            job_identifier=self._job_identifier,
            media_type=self._media_type,
            processed=Path(PATH_PROCESSED, original_filenamepath),
            captured_original=captured_original,
            pipeline_config=self._configuration_set.processing.model_dump(mode="json"),
            has_audio=self._has_audio,
        )

        # apply video pipeline:
        process_video(captured_original, mediaitem)

        assert mediaitem.processed.is_file()
        assert mediaitem.captured_original and mediaitem.captured_original.is_file()

        # out to db/ui
        self.set_results(mediaitem, mediaitem.id)

        logger.info(f"capture {mediaitem=} successful")

    def on_exit_completed(self):
        pass

    def on_enter_finished(self):
        pass
