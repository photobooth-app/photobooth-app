"""
One session per camera. It connects, reconnects with backoff, puts the camera to standby,
takes photos and reads the live view. All of that is done here once, drivers only talk to the hardware.
"""

import asyncio
import logging
import math
import queue
import threading
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ...utils.backoff import Backoff
from ...utils.exceptions import BackendNotRunning, CameraBusy, CameraConfigError, CameraUnavailable, CaptureFailed
from .base import Camera, CameraStats
from .driver import CameraDriver, Mode, Picture
from .encoder import PreviewEncoder, StillEncoder
from .framehub import Frame, FrameHub
from .framerate import Framerate
from .loop import CameraLoop

logger = logging.getLogger(__name__)


class State(Enum):
    STOPPED = "stopped"
    CONNECTING = "connecting"
    RUNNING = "running"
    RECONNECTING = "reconnecting"
    HUNG = "hung"  # a call into the driver does not return
    FAILED = "failed"  # until the app is reloaded


class DriverHost:
    """
    Runs all calls of one driver on one thread. It is a daemon thread on purpose:
    a call into a library that never returns must not keep the app from exiting.
    """

    def __init__(self, name: str):
        self._calls: queue.SimpleQueue[tuple[Future, Callable, tuple] | None] = queue.SimpleQueue()
        threading.Thread(name=f"camera_{name}", target=self._run, daemon=True).start()

    def submit(self, fn: Callable, *args) -> Future:
        future: Future = Future()
        self._calls.put((future, fn, args))
        return future

    def close(self):
        """the thread ends after the calls submitted before"""
        self._calls.put(None)

    def _run(self):
        while call := self._calls.get():
            future, fn, args = call
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(fn(*args))
                except BaseException as exc:
                    future.set_exception(exc)


@dataclass
class _Request:
    view: int
    multicam: bool
    future: asyncio.Future[list[Path]]

    @property
    def is_open(self) -> bool:
        """false if answered already or the caller gave up"""
        return not self.future.done()

    def fail(self, error: Exception):
        if self.is_open:
            self.future.set_exception(error)


class CameraSession(Camera):
    RETRY_DELAY = 2.0  # seconds, doubled with every failure in a row
    MAX_RETRY_DELAY = 20.0
    STABLE_AFTER = 30.0  # a connection lasting this long starts over with the short delay
    MAX_BROKEN_PICTURES = 5  # in a row, fewer are skipped
    PREPARE_HOLD = 30.0  # back to the preview or standby if no photo follows prepare_still
    AFTER_PHOTO_HOLD = 3.0  # stays ready that long after a photo, the next countdown of a series follows at once
    STOP_TIMEOUT = 10.0  # a call into hardware may never return, that must not hang the app
    INTERRUPTION_GRACE = 30.0  # seconds of reconnecting before missing frames count as failure

    def __init__(self, driver: CameraDriver, loop: CameraLoop):
        self.driver = driver
        self.name = driver.__class__.__name__

        self._loop = loop
        # created on start
        self.backoff: Backoff
        self._host: DriverHost
        self._hub: FrameHub
        self._still_encoder: StillEncoder
        self._preview_encoder: PreviewEncoder
        self._task: asyncio.Task | None = None
        self._save_tasks: set[asyncio.Task] = set()
        self._saving: list[_Request] = []  # taken, not yet written to disk
        self._wake = asyncio.Event()

        self._state = State.STOPPED
        self._mode: Mode | None = None  # None: the camera needs to be configured
        self._switching = False
        self._pending: _Request | None = None
        self._active: _Request | None = None
        self._last_demand: float | None = None
        self._prepare_requested = False
        self._prepared_at: float | None = None
        self._ready_until = 0.0  # keep the photo configuration during a countdown and briefly after capture
        self._last_picture = 0.0
        self._interrupted_since: float | None = None
        self._broken_pictures: Counter[int | None] = Counter()  # per view, in a row
        self._last_error: str | None = None
        self._fault: Exception | None = None
        self._generation = 0  # to tell apart pictures of an earlier connection
        # both count the view shown as live view, cameras may have more
        self._device_framerate = Framerate()
        self._preview_framerate = Framerate()

    def __str__(self):
        return str(self.driver)

    # ---------------------------------------------------------
    # start and stop, called from outside of the camera loop
    # ---------------------------------------------------------

    def start(self):
        if self._state is not State.STOPPED:
            return

        self._host = DriverHost(self.name)
        self._still_encoder = StillEncoder(self.name, self.driver.orientation, self.driver.file_prefix)
        self._preview_encoder = PreviewEncoder(self.name, self.driver.orientation, self._on_preview_frame, self._on_preview_error)
        self._loop.run(self._start())

    def stop(self):
        if self._state is State.STOPPED:
            return

        self._loop.run(self._shutdown())

    async def _start(self):
        self._hub = FrameHub(self.driver.num_views)
        self.backoff = Backoff(self.RETRY_DELAY, self.MAX_RETRY_DELAY, self.STABLE_AFTER)
        self._mode = None
        self._last_demand = None
        self._ready_until = 0.0
        self._interrupted_since = None
        self._set_state(State.CONNECTING)
        self._task = asyncio.create_task(self._run(), name=f"session {self}")

    async def _shutdown(self):
        self._state = State.STOPPED
        # first wake up everybody waiting, so they do not need to wait for their timeout
        self._fail_requests(BackendNotRunning(f"{self} stopped"))
        self._hub.close()

        if self._task:
            self._task.cancel()
            await asyncio.wait([self._task])
            self._task = None

        for task in self._save_tasks:
            task.cancel()
        self._saving.clear()

        closed = asyncio.wrap_future(self._host.submit(self.driver.close))
        done, _ = await asyncio.wait([closed], timeout=self.STOP_TIMEOUT)
        if not done:
            logger.critical(f"{self} did not stop within {self.STOP_TIMEOUT}s, leaving the blocked driver behind")
            closed.add_done_callback(lambda f: f.cancelled() or f.exception())
        elif exc := closed.exception():
            logger.warning(f"error closing {self}: {exc!r}")

        self._host.close()
        self._preview_encoder.close()
        self._still_encoder.close()

    # ---------------------------------------------------------
    # used by the acquisition service
    # ---------------------------------------------------------

    async def capture_still(self, view: int | None) -> Path:
        return (await self._submit(self.driver.still_view if view is None else view, multicam=False))[0]

    async def capture_multicam(self) -> list[Path]:
        if self.driver.num_views < 2:
            raise RuntimeError(f"cannot get multicam files as {self} has only {self.driver.num_views} subdevices but needs at least 2.")

        return await self._submit(0, multicam=True)

    async def next_frame(self, view: int | None, after: int | None, timeout: float) -> Frame:
        if self._state is State.STOPPED:
            raise BackendNotRunning(f"{self} stopped")

        self._demand()  # asking for frames keeps the camera awake
        return await self._hub.next(self.driver.video_view if view is None else view, after, timeout)

    def request_mode(self, mode: Mode):
        self._loop.call_soon(self._apply_mode_request, mode)

    def prepare_still(self):
        self.request_mode(Mode.STILL)

    def reconnect(self):
        """close and open the camera again"""
        self._loop.call_soon(self._set_fault, self._generation, RuntimeError("reconnect requested"))

    def is_interrupted(self) -> bool:
        if self._state in (State.STOPPED, State.FAILED, State.HUNG):
            return False  # no telling when or whether frames come again

        # requests answered or given up on may still be referenced
        capturing = any(request and request.is_open for request in (self._pending, self._active))
        if capturing or self._switching or (self._mode is Mode.STILL and not self.driver.can_preview_in_still_mode):
            return True

        if self._state in (State.CONNECTING, State.RECONNECTING):
            since = self._interrupted_since
            return since is not None and time.monotonic() - since < self.INTERRUPTION_GRACE

        return False

    def is_running(self) -> bool:
        return self._state is State.RUNNING

    def stats(self) -> CameraStats:
        stats = CameraStats(
            backend_name=self.name,
            mode=self._mode.value if self._mode else "unknown",
            device_fps=self._device_framerate.fps,
            state=self._state.value,
            preview_fps=self._preview_framerate.fps,
            last_error=self._last_error,
        )

        return self.driver.extend_stats(stats)

    # ---------------------------------------------------------
    # everything below runs in the camera loop
    # ---------------------------------------------------------

    async def _submit(self, view: int, multicam: bool) -> list[Path]:
        if self._state is State.STOPPED:
            raise BackendNotRunning(f"{self} stopped")
        if self._state in (State.FAILED, State.HUNG):
            raise CameraUnavailable(f"{self} is not available: {self._last_error}")
        if any(request and request.is_open for request in (self._pending, self._active)):
            raise CameraBusy(f"{self} is taking a photo already")

        request = _Request(view, multicam, asyncio.get_running_loop().create_future())
        self._pending = request
        self._demand(for_still=True)

        try:
            # a request timing out or cancelled is not executed anymore
            return await asyncio.wait_for(request.future, self.driver.capture_timeout)
        except TimeoutError:
            if self._state in (State.CONNECTING, State.RECONNECTING):
                raise CameraUnavailable(f"{self} is not connected: {self._last_error}") from None
            raise TimeoutError(f"timeout waiting for the photo of {self}") from None

    def _demand(self, for_still: bool = False):
        """wake the camera up, keep streaming the preview for a while"""
        if not for_still or self.driver.stream_for_stills:
            self._last_demand = time.monotonic()
        self._wake.set()

    def _apply_mode_request(self, mode: Mode):
        if mode is Mode.STANDBY:
            self._last_demand = None
            self._ready_until = 0.0
            self._prepare_requested = False
            self._wake.set()
            return

        if mode is Mode.STILL:
            self._prepare_requested = True
        self._demand(for_still=mode is Mode.STILL)

    def _set_state(self, state: State):
        if state in (State.CONNECTING, State.RECONNECTING) and self._interrupted_since is None:
            self._interrupted_since = time.monotonic()
        self._state = state

    def _fail_requests(self, error: Exception):
        for request in (self._pending, self._active, *self._saving):
            if request:
                request.fail(error)
        self._pending = None

    async def _run(self):
        while True:
            try:
                self._set_state(State.CONNECTING)
                await self._call(self.driver.open)
                self.backoff.connected()
                self._state = State.RUNNING
                self._mode = None
                await self._serve()
            except CameraConfigError as exc:
                logger.critical(f"{self} failed permanently: {exc}. Check the settings and reload.")
                self._last_error = str(exc)
                self._state = State.FAILED
                self._fail_requests(CameraUnavailable(f"{self} failed permanently: {exc}"))
                await self._close_driver()
                return
            except Exception as exc:
                if self.backoff.is_new_error(exc):  # a missing camera would fill the log with the same traceback
                    logger.error(f"{self} interrupted: {exc}", exc_info=exc)
                self._last_error = f"{exc.__class__.__name__}: {exc}"

            self._set_state(State.RECONNECTING)
            self._generation += 1
            self._preview_encoder.clear()
            self._broken_pictures.clear()
            self._fault = None
            self._mode = None
            # before closing, which may take long and must not count as time of a working connection
            delay = self.backoff.next_delay()
            await self._close_driver()

            logger.warning(f"{self} failed (attempt {self.backoff.attempts}), trying again in {delay}s: {self._last_error}")
            await asyncio.sleep(delay)

    async def _close_driver(self):
        try:
            await self._call(self.driver.close)
        except Exception as exc:
            logger.warning(f"error closing {self}: {exc!r}")

    async def _call(self, fn: Callable, *args):
        """call into the driver on its thread"""
        future = asyncio.wrap_future(self._host.submit(fn, *args))
        # avoid "exception never retrieved" if the session is cancelled while the call is running
        future.add_done_callback(lambda f: f.cancelled() or f.exception())

        done, _ = await asyncio.wait([future], timeout=self.driver.call_timeout)
        if not done:
            call = getattr(fn, "__name__", "a call")
            error = CameraUnavailable(f"{self} does not respond, {call}() did not return within {self.driver.call_timeout}s")
            logger.critical(str(error))
            self._last_error = str(error)
            state, self._state = self._state, State.HUNG
            self._fail_requests(error)
            await asyncio.wait([future])  # no other call is possible before this one returned
            self._state = state
            # a camera slow to connect works nevertheless, after any other call it is better to start over
            if fn != self.driver.open:
                raise error

        return future.result()

    async def _serve(self):
        self._last_picture = time.monotonic()

        while True:
            self._wake.clear()

            if fault := self._fault:
                self._fault = None
                raise fault

            if request := self._take_request():
                await self._capture(request)
            elif self._preview_wanted():
                await self._preview()
            else:
                await self._rest()

    def _take_request(self) -> _Request | None:
        request, self._pending = self._pending, None
        if request and request.is_open:
            self._active = request
            return request

        return None

    def _preview_wanted(self) -> bool:
        if self._last_demand is None:
            return False

        return self.driver.idle_timeout is None or time.monotonic() - self._last_demand < self.driver.idle_timeout

    async def _switch(self, mode: Mode):
        if mode is self._mode:
            return

        self._switching = True
        try:
            await self._call(self.driver.set_mode, mode)
        finally:
            self._switching = False

        logger.debug(f"{self} switched to {mode.name}")
        self._mode = mode
        self._last_picture = time.monotonic()

    def _stay_ready(self, seconds: float):
        self._ready_until = time.monotonic() + seconds

    def _prepare_countdown(self):
        if self._prepare_requested:
            self._prepare_requested = False
            self._stay_ready(self.PREPARE_HOLD)

    async def _rest(self):
        """nobody asks for the live view: wait in standby, or ready for the next photo"""
        self._prepare_countdown()
        remaining = self._ready_until - time.monotonic()
        if self._ready_until and self.driver.idle_timeout is None:
            remaining = math.inf  # disabled standby keeps an idle camera ready indefinitely
        mode = Mode.STILL if remaining > 0 else Mode.STANDBY
        if mode is not self._mode:
            logger.info(f"{self} goes to standby" if mode is Mode.STANDBY else f"{self} is ready for a photo")

        await self._switch(mode)
        self._preview_encoder.clear()
        self._prepared_at = None
        self._interrupted_since = None

        try:
            async with asyncio.timeout(remaining if 0 < remaining < math.inf else None):
                await self._wake.wait()
        except TimeoutError:
            pass  # no photo followed

    async def _capture(self, request: _Request):
        self._prepare_requested = False
        try:
            await self._switch(Mode.STILL)
            if not request.is_open:  # the caller gave up while the camera was switching
                return

            if request.multicam:
                pictures: list[Picture] = await self._call(self.driver.capture_multicam)
            else:
                pictures = [await self._call(self.driver.capture_still, request.view)]
        except CaptureFailed as exc:
            logger.warning(f"{self} could not take the photo: {exc}")
            request.fail(exc)
            return
        except Exception as exc:
            request.fail(RuntimeError(f"capture failed: {exc!r}"))
            raise
        finally:
            self._active = None
            self._prepared_at = None
            self._last_picture = time.monotonic()
            self._stay_ready(self.AFTER_PHOTO_HOLD)
            self._demand(for_still=True)  # another photo might follow

        if request.is_open:
            # the camera is free again, converting and writing happens on the side
            self._saving.append(request)
            task = asyncio.create_task(self._save(pictures, request))
            self._save_tasks.add(task)
            task.add_done_callback(self._save_tasks.discard)

    async def _save(self, pictures: list[Picture], request: _Request):
        results = await asyncio.gather(*(asyncio.wrap_future(self._still_encoder.save(p)) for p in pictures), return_exceptions=True)
        paths = [result for result in results if isinstance(result, Path)]
        errors = [result for result in results if isinstance(result, BaseException)]

        if errors:
            # errors of the file system, e.g. a full disk, have an error number. Another photo could not be written either,
            # anything else is about the data of this one, so taking it again may help.
            unwritable = next((error for error in errors if isinstance(error, OSError) and error.errno is not None), None)
            error = unwritable or errors[0]
            logger.error(f"{self} cannot save the photo: {error!r}")
            failure = RuntimeError if unwritable else CaptureFailed
            request.fail(failure(f"cannot save the photo: {error!r}"))

        if request.is_open:
            request.future.set_result(paths)
        else:  # failed, or nobody waits for it anymore
            for path in paths:
                path.unlink(missing_ok=True)

        self._saving.remove(request)

    async def _preview(self):
        if self.driver.can_preview_in_still_mode:
            self._prepare_countdown()
            await self._switch(Mode.STILL if time.monotonic() < self._ready_until else Mode.PREVIEW)
        else:
            await self._switch(Mode.PREVIEW)
            if self._prepare_requested:
                self._prepare_requested = False
                await self._call(self.driver.prepare_still)
                self._prepared_at = time.monotonic()
            elif self._prepared_at and time.monotonic() - self._prepared_at > self.PREPARE_HOLD:
                self._prepared_at = None
                self._mode = None  # configure the preview again
                return

        picture = await self._call(self.driver.read_preview, 1.0)
        if picture:
            self._preview_encoder.offer(picture, self._generation)

        if picture and self._is_live_view(picture.view):
            self._last_picture = time.monotonic()
            self._device_framerate.add_frame()
        elif time.monotonic() - self._last_picture > self.driver.stall_timeout:
            raise TimeoutError(f"no preview pictures for {self.driver.stall_timeout}s")

    def _is_live_view(self, view: int | None) -> bool:
        """multiple views may have their own pictures, the one of the video view tells if the camera is fine"""
        return view is None or view == self.driver.video_view

    # called by the preview encoder thread

    def _on_preview_frame(self, generation: int, picture: Picture, jpeg: bytes):
        self._loop.call_soon(self._publish, generation, picture.view, jpeg, picture.timestamp)

    def _on_preview_error(self, generation: int, picture: Picture, exc: Exception):
        self._loop.call_soon(self._skip_broken_picture, generation, picture.view, exc)

    def _publish(self, generation: int, view: int | None, jpeg: bytes, timestamp: float):
        if generation == self._generation and self._state is not State.STOPPED:
            self._broken_pictures[view] = 0
            if self._is_live_view(view):
                self._interrupted_since = None  # only a picture that can be shown ends an interruption
                self._preview_framerate.add_frame()
            self._hub.publish(view, jpeg, timestamp)

    def _skip_broken_picture(self, generation: int, view: int | None, exc: Exception):
        """cameras deliver a broken picture now and then, only many in a row are a reason to reconnect"""
        if generation != self._generation:
            return

        logger.warning(f"{self} cannot convert a preview picture: {exc!r}")
        self._broken_pictures[view] += 1
        if self._broken_pictures[view] >= self.MAX_BROKEN_PICTURES:
            self._set_fault(generation, RuntimeError(f"cannot convert the preview pictures: {exc!r}"))

    def _set_fault(self, generation: int, exc: Exception):
        """make the session reconnect"""
        if generation == self._generation and self._state is State.RUNNING:
            self._fault = exc
            self._wake.set()
