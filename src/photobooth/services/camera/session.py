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
from collections.abc import Callable, Generator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from ...utils.backoff import Backoff
from ...utils.exceptions import BackendNotRunning, CameraBusy, CameraConfigError, CameraUnavailable, CaptureFailed
from ..backends.utils.rotate_exif import parse_orientation
from .base import Camera, CameraStats
from .driver import CameraDriver, Mode, Picture
from .encoder import PreviewEncoder, StillEncoder
from .framehub import Frame, FrameHub, SourceFrame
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
    INTERRUPTION_GRACE = 30.0  # seconds from losing the connection until the camera is given up on, unless it delivers again

    def __init__(self, driver: CameraDriver, loop: CameraLoop, livestream_framerate: int | None = None):
        """livestream_framerate: pictures per second of the live view at most, None passes all on"""
        self.driver = driver
        self.name = driver.__class__.__name__

        self._loop = loop
        self._livestream_framerate = livestream_framerate
        # created on start
        self.backoff: Backoff
        self._host: DriverHost
        self._hub: FrameHub
        self._still_encoder: StillEncoder
        self._task: asyncio.Task | None = None
        self._save_tasks: set[asyncio.Task] = set()
        self._saving: list[_Request] = []  # taken, not yet written to disk
        self._wake = asyncio.Event()

        self._state = State.STOPPED
        self._mode: Mode | None = None  # None: the camera needs to be configured
        self._pending: _Request | None = None
        self._active: _Request | None = None
        self._last_demand: float | None = None
        # what a countdown, a photo or the recorder ask for, afterwards the camera is in its default mode again
        self._wanted_mode = Mode.STILL
        self._recording = threading.Event()
        self._photo_owner: asyncio.Task | None = None
        self._wanted_until = 0.0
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
        self._loop.run(self._start())

    def stop(self):
        if self._state is State.STOPPED:
            return

        self._loop.run(self._shutdown())

    async def _start(self):
        encoder = PreviewEncoder(self.name, self.driver.orientation)
        self._hub = FrameHub(self.driver.num_views, encoder, parse_orientation(self.driver.orientation), self._on_preview, self._livestream_framerate)
        self.backoff = Backoff(self.RETRY_DELAY, self.MAX_RETRY_DELAY, self.STABLE_AFTER)
        self._mode = None
        self._last_demand = None
        self._wanted_until = 0.0
        self._interrupted_since = None
        self._set_state(State.CONNECTING)
        self._task = asyncio.create_task(self._run(), name=f"session {self}")

    async def _shutdown(self):
        self._state = State.STOPPED
        self._recording.clear()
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
        self._still_encoder.close()

    # ---------------------------------------------------------
    # used by the acquisition service
    # ---------------------------------------------------------

    async def capture_still(self, view: int | None) -> Path:
        return (await self._submit(self.driver.still_view if view is None else view, multicam=False))[0]

    async def capture_multicam(self) -> list[Path]:
        return await self._submit(0, multicam=True)

    async def next_frame(self, view: int | None, after: int | None, timeout: float) -> Frame:
        if self._state is State.STOPPED:
            raise BackendNotRunning(f"{self} stopped")

        self._demand()  # asking for frames keeps the camera awake
        return await self._hub.next(self.driver.video_view if view is None else view, after, timeout)

    async def next_source(self, after: int | None, timeout: float) -> SourceFrame:
        if self._state is State.STOPPED:
            raise BackendNotRunning(f"{self} stopped")
        self._demand()
        return await self._hub.next_source(self.driver.video_view, after, timeout)

    def _photo_busy(self, owner: asyncio.Task | None = None) -> bool:
        pending = self._pending
        reserved = self._photo_owner is not None and self._photo_owner is not owner
        return reserved or self._active is not None or (pending is not None and pending.is_open)

    def _check_free(self, *, owner: asyncio.Task | None = None):
        if self._state is State.STOPPED:
            raise BackendNotRunning(f"{self} stopped")
        if self._recording.is_set():
            raise CameraBusy(f"{self} is recording a video")
        if self._photo_busy(owner):
            raise CameraBusy(f"{self} is taking a photo already")
        if self._state in (State.FAILED, State.HUNG):
            raise CameraUnavailable(f"{self} is not available: {self._last_error}")

    @contextmanager
    def reserve_photo(self) -> Generator[None, None, None]:
        # Only this task may submit a capture while its hooks and retries are running.
        self._check_free()
        self._photo_owner = asyncio.current_task()
        try:
            yield
        finally:
            self._photo_owner = None

    async def reserve_recording(self) -> threading.Event:
        # Serialized with photo reservations and _submit on the camera loop.
        self._check_free()
        recording = threading.Event()
        recording.set()
        self._recording = recording
        self._wanted_until = 0.0
        self._demand()
        return recording

    def request_mode(self, mode: Mode):
        if not self._queue_mode(mode):
            raise CameraBusy(f"{self} is capturing")

    def prepare_still(self) -> bool:
        return self._queue_mode(Mode.STILL)

    def prepare_video(self) -> bool:
        return self._queue_mode(Mode.PREVIEW)

    def _queue_mode(self, mode: Mode) -> bool:
        if self._recording.is_set() or self._photo_busy():
            return False
        self._loop.call_soon(self._apply_mode_request, mode)
        return True

    def reconnect(self):
        """close and open the camera again"""
        self._loop.call_soon(self._set_fault, self._generation, RuntimeError("reconnect requested"))

    def is_available(self) -> bool:
        # A photo, another mode or a camera slow to deliver pause the live view, none of that is a failure. Only the
        # session knows whether the camera is lost: it connects again, and gives up if that takes too long.
        if self._state in (State.STOPPED, State.FAILED, State.HUNG):
            return False  # no telling when or whether frames come again

        since = self._interrupted_since  # set while the camera is connected again, until it delivers a picture
        return since is None or time.monotonic() - since < self.INTERRUPTION_GRACE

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
        self._check_free(owner=asyncio.current_task())
        if multicam and self.driver.num_views < 2:
            raise RuntimeError(f"cannot get multicam files as {self} has only {self.driver.num_views} subdevices but needs at least 2.")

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
        if self._recording.is_set() or self._photo_busy():
            return  # a capture started while the command was queued
        if mode is Mode.STANDBY:
            self._last_demand = None
            self._wanted_until = 0.0
            self._wake.set()
            return

        self._want(mode, self.PREPARE_HOLD)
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
            self._hub.clear()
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
        if self._recording.is_set():
            return True
        if self._last_demand is None:
            return False

        return self.driver.idle_timeout is None or time.monotonic() - self._last_demand < self.driver.idle_timeout

    async def _switch(self, mode: Mode):
        if mode is self._mode:
            return

        await self._call(self.driver.set_mode, mode)
        logger.debug(f"{self} switched to {mode.name}")
        self._mode = mode
        self._last_picture = time.monotonic()

    def _want(self, mode: Mode, seconds: float):
        self._wanted_mode = mode
        self._wanted_until = time.monotonic() + seconds

    async def _rest(self):
        """nobody asks for the live view: wait in standby, or ready for the next photo"""
        ready_until = self._wanted_until if self._wanted_mode is Mode.STILL else 0.0
        remaining = ready_until - time.monotonic()
        if ready_until and self.driver.idle_timeout is None:
            remaining = math.inf  # disabled standby keeps an idle camera ready indefinitely
        mode = Mode.STILL if remaining > 0 else Mode.STANDBY
        if mode is not self._mode:
            logger.info(f"{self} goes to standby" if mode is Mode.STANDBY else f"{self} is ready for a photo")

        await self._switch(mode)
        self._hub.clear()
        self._interrupted_since = None

        try:
            async with asyncio.timeout(remaining if 0 < remaining < math.inf else None):
                await self._wake.wait()
        except TimeoutError:
            pass  # no photo followed

    async def _capture(self, request: _Request):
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
            self._last_picture = time.monotonic()
            self._want(Mode.STILL, self.AFTER_PHOTO_HOLD)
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
        if self.driver.can_preview_in_still_mode and not self._recording.is_set():
            mode = self._wanted_mode if time.monotonic() < self._wanted_until else self.driver.default_mode
        else:
            mode = Mode.PREVIEW  # STILL only once the photo is taken
        await self._switch(mode)

        picture = await self._call(self.driver.read_preview, 1.0)
        if picture:
            picture.video_requested = self._recording.is_set() and mode is Mode.PREVIEW
            self._hub.publish(picture, mode)

        if picture and self._is_live_view(picture.view):
            self._last_picture = time.monotonic()
            self._device_framerate.add_frame()
        elif time.monotonic() - self._last_picture > self.driver.stall_timeout:
            raise TimeoutError(f"no preview pictures for {self.driver.stall_timeout}s")

    def _is_live_view(self, view: int | None) -> bool:
        """multiple views may have their own pictures, the one of the video view tells if the camera is fine"""
        return view is None or view == self.driver.video_view

    def _on_preview(self, view: int | None, exc: Exception | None):
        if exc is None:
            self._broken_pictures[view] = 0
            if self._is_live_view(view):
                self._interrupted_since = None
                self._preview_framerate.add_frame()
            return

        logger.warning(f"{self} cannot convert a preview picture: {exc!r}")
        self._broken_pictures[view] += 1
        if self._broken_pictures[view] >= self.MAX_BROKEN_PICTURES:
            self._set_fault(self._generation, RuntimeError(f"cannot convert the preview pictures: {exc!r}"))

    def _set_fault(self, generation: int, exc: Exception):
        """make the session reconnect"""
        if generation == self._generation and self._state is State.RUNNING:
            self._fault = exc
            self._wake.set()
