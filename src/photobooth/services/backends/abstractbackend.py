import logging
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from photobooth.utils.stoppablethread import StoppableThread

from ...utils.exceptions import BackendNotRunning
from ...utils.resilientservice import ResilientService
from ..config.groups.cameras import Orientation
from .utils.rotate_exif import set_exif_orientation

logger = logging.getLogger(__name__)

Modes = Literal["still", "video", "standby"]


@dataclass
class BackendStats:
    """
    defines some common stats - if backend supports, they return these properties,
    if not, may be 0 or None
    """

    backend_name: str
    mode: str
    device_fps: int


@dataclass
class LoresBroadcastRes:
    # jpeg data as bytes
    data: bytes
    # condition when frame is avail
    condition: threading.Condition


@dataclass
class CaptureRequest(ABC):
    id: uuid.UUID
    error: Exception | None = field(default=None, kw_only=True)
    condition: threading.Condition = field(default_factory=threading.Condition, kw_only=True)

    @property
    @abstractmethod
    def has_result(self) -> bool: ...

    def fail(self, error: Exception):
        """Inform the waiting caller about the failure immediately. Ignored if the request is completed already."""
        with self.condition:
            if self.has_result or self.error:
                return
            self.error = error
            self.condition.notify_all()

    def wait(self, timeout: float):
        """Wait until the result is available, raises if the capture failed."""
        with self.condition:
            ok = self.condition.wait_for(lambda: self.has_result or self.error is not None, timeout=timeout)

            if self.has_result:
                return
            if isinstance(self.error, BackendNotRunning):
                raise BackendNotRunning(str(self.error))
            if self.error:
                raise RuntimeError(f"capture failed: {self.error!r}") from self.error
            if not ok:
                raise TimeoutError("timeout waiting for hires frame")


@dataclass
class StillRequest(CaptureRequest):
    subdevice_index: int
    result_file: Path | None = None

    @property
    def has_result(self) -> bool:
        return self.result_file is not None


@dataclass
class MulticamRequest(CaptureRequest):
    result_files: list[Path] | None = None

    @property
    def has_result(self) -> bool:
        return self.result_files is not None


@dataclass
class Framerate:
    """Thread-safe rolling-window FPS calculator."""

    _timestamps: deque[int] = field(default_factory=lambda: deque(maxlen=5))
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add_frame(self) -> None:
        with self._lock:
            self._timestamps.append(time.monotonic_ns())

    @property
    def fps(self) -> int:
        with self._lock:
            # need at least 2 timestamps for fps calc
            if len(self._timestamps) < 2:
                return 0

            # invalidate outdated fps data after 1 sec of no frame received
            elapsed_since_last_add_frame = (time.monotonic_ns() - self._timestamps[-1]) * 1e-9
            if elapsed_since_last_add_frame > 1:
                self._timestamps.clear()

                return 0

            deltas = [self._timestamps[i] - self._timestamps[i - 1] for i in range(1, len(self._timestamps))]

        avg_delta_ns = sum(deltas) / len(deltas)
        return int(round(1.0 / (avg_delta_ns * 1e-9), 0))

    def _remaining_ns(self, target_fps: int) -> int:
        """
        Return remaining nanoseconds until the next frame should be processed.
        Positive → too early (should wait or skip)
        Zero/negative → OK to process now
        """
        if target_fps <= 0:
            return 0  # unlimited FPS

        target_delta_ns = int(1e9 / target_fps)

        with self._lock:
            if not self._timestamps:
                return 0  # no history → allow first frame
            last_ts = self._timestamps[-1]

        now = time.monotonic_ns()
        elapsed = now - last_ts
        return target_delta_ns - elapsed

    def wait_until_fps(self, target_fps: int) -> None:
        """public api, blocking"""
        remaining = self._remaining_ns(target_fps)
        if remaining > 0:
            time.sleep(remaining / 1e9)

    def should_process_frame(self, target_fps: int) -> bool:
        """public api, non-blocking"""
        # TODO: validate 0.5 tolerance.
        return self._remaining_ns(target_fps) <= int(0.5e9 / target_fps)


class ModeController:
    """
    Einfacher Mode-Controller mit:
    - requested_mode (Thread-agnostisch)
    - active_mode (nur im Stream-Thread gesetzt)
    - automatischem Standby nach Idle
    """

    def __init__(self, backend: "AbstractBackend", idle_timeout: float | None = None):
        self.backend = backend
        self.idle_timeout = idle_timeout

        # schützt intern den mode-wechsel intern
        self._int_lock = threading.Lock()
        # schützt wenn extern acquired damit der modus garantiert bleibt und kein idle timeout oder livepreview request dazwischen geht
        # der R-lock kann mehrfach genommen werden VOM SELBEN THREAD.
        # das ist was wir brauchen um den mode request abzusetzen und dann im camera thread zu wechseln
        self.ext_mode_switch_lock = threading.RLock()

        self.requested_mode: Modes = "standby"
        self.active_mode: Modes | None = None
        self._needs_init = False  # active_mode is kept while recovering, the live view uses it to decide whether to wait
        self._last_live_request: float | None = time.monotonic()
        self._monitor_thread: StoppableThread | None = None

    def start(self):
        if self.idle_timeout:
            assert self.idle_timeout > 5, "The idle timeout to set the camera to standby needs to be disabled or at least 5s."

            self._monitor_thread = StoppableThread(name="modecontroller_monitor", target=self._idle_monitor, daemon=True)
            self._monitor_thread.start()

    def stop(self):
        if self._monitor_thread:
            self._monitor_thread.stop()
            self._monitor_thread.join()

    # ---------------------------------------------------------
    # Öffentliche API (kann aus jedem Thread aufgerufen werden)
    # ---------------------------------------------------------

    def reinitialize(self):
        """apply init and mode settings again on the next process_switchmode, because a (re)opened device lost them."""
        with self._int_lock:
            self._needs_init = True

    def request_mode(self, mode: Modes):
        with self._int_lock:
            self.requested_mode = mode

    def request_video(self):
        """usually requested when creating a video but also for livestream. livestream request video on every frame to reset the timer.
        the stream thread needs to ensure a still capture is not interupted by another request to video!"""
        with self._int_lock:
            self._last_live_request = time.monotonic()
            self.requested_mode = "video"

    def request_still(self):
        with self._int_lock:
            self._last_live_request = time.monotonic()
            self.requested_mode = "still"

    def request_standby(self):
        self.request_mode("standby")

    def request_standby_if_not_video_requested(self):
        with self._int_lock:
            if self.requested_mode == "video":
                return

            self.requested_mode = "standby"

    def reset_standby_timer(self):
        with self._int_lock:
            self._last_live_request = time.monotonic()

    @property
    def is_mode_change_pending(self):
        with self._int_lock:
            return self.requested_mode != self.active_mode

    def _idle_monitor(self):
        """Monitor thread function to request standby if no livestream is requested for idle_timeout seconds"""
        assert self.idle_timeout
        assert self._monitor_thread

        logger.info(f"pausing livestream on backend {self.backend} after {self.idle_timeout}s is enabled.")

        # wait on the stop event instead of sleeping, so stop() does not need to wait for the interval to elapse
        while not self._monitor_thread._stop_event.wait(1):
            should_standby = False
            with self._int_lock:
                if self._last_live_request is not None:
                    idle = time.monotonic() - self._last_live_request
                    if idle > self.idle_timeout and self.active_mode in ("video", "still"):
                        self._last_live_request = None
                        self.requested_mode = "standby"
                        should_standby = True

            if should_standby:
                logger.info(f"pause camera stream after {self.idle_timeout} idle timeout.")

    def process_switchmode(self, immediate_forced_mode: Modes | None = None):
        """Wird im stream-thread aufgerufen, wenn es passend für einen potentiellen mode-switch ist"""

        # Wenn extern freeze aktiv → kein mode switch, ext_lock ist ein RLock, der vom aufrufenden thread genommen wird und hier
        # erst wenn beide frei sind, ist ein neuer mode-wechsel möglich.

        with self.ext_mode_switch_lock:
            with self._int_lock:
                if immediate_forced_mode:
                    self.requested_mode = immediate_forced_mode

                req = self.requested_mode
                act = None if self._needs_init else self.active_mode

                # Kein Modewechsel nötig
                if req == act:
                    return

            # Release _int_lock before running potentially slow blocking camera I/O so other threads
            # can still update requested_mode or reset the standby timer while the switch runs.
            # if act is None, in every case run the init handle first
            # this ensures on first call of process_switchmode the device
            # is initialized with the desired params properly.
            if act is None:
                logger.info(f"camera not yet configured after (re)start, apply device init config now on backend {self.backend}")
                self.backend._handle_switchmode_init()

            logger.info(f"changing mode from {act} to {req} on backend {self.backend}")

            # Modewechsel durchführen
            if req == "video":
                self.backend._handle_switchmode_video_mode()
            elif req == "still":
                self.backend._handle_switchmode_still_mode()
            elif req == "standby":
                self.backend._handle_switchmode_standby()

            # Mode ist jetzt aktiv
            with self._int_lock:
                self.active_mode = req
                self._needs_init = False

            logger.info("changing mode completed")


class AbstractBackend(ResilientService, ABC):
    @abstractmethod
    def _handle_switchmode_init(self):
        """called during device setup"""

    @abstractmethod
    def _handle_switchmode_standby(self):
        """called internally by supervising if liveview frames are requested"""

    @abstractmethod
    def _handle_switchmode_video_mode(self):
        """called externally via events and used to change to a preview mode if necessary"""

    @abstractmethod
    def _handle_switchmode_still_mode(self):
        """called externally via events and used to change to a capture mode if necessary"""

    @abstractmethod
    def __init__(self, orientation: Orientation, num_subdevices: int, idle_timeout: float | None):
        # init
        self._orientation: Orientation = orientation
        self._num_subdevices = num_subdevices
        self._idle_timeout = idle_timeout
        self.is_video_backend = True

        # statisitics attributes
        self._framerate: Framerate = Framerate()

        self._mode_machine = ModeController(self, idle_timeout=self._idle_timeout)

        # lores broadcast and ...
        self._lores_data = [LoresBroadcastRes(data=b"", condition=threading.Condition()) for _ in range(self._num_subdevices)]
        # ... hires queue
        self._hires_queue: deque[StillRequest | MulticamRequest] = deque(maxlen=1)
        self._hires_lock = threading.Lock()
        self._active_request: StillRequest | MulticamRequest | None = None  # taken from the queue by the backend, not completed yet
        self._unavailable: Exception | None = None  # set if there is no service running (anymore) that could process requests

        super().__init__()

    def __str__(self):
        return f"{self.__class__.__name__}"

    def __repr__(self):
        return f"{self.__class__.__name__}"

    def get_stats(self) -> BackendStats:
        base = BackendStats(
            backend_name=self.__class__.__name__,
            mode=self._mode_machine.active_mode or "unknown",
            device_fps=self._framerate.fps,
        )

        return self._extend_stats(base)

    def _extend_stats(self, base: BackendStats) -> BackendStats:
        return base  # default: no extension, otherwise override in the backend

    def _frame_tick(self):
        """call by backends implementation when frame is delivered, so the fps can be calculated..."""
        self._framerate.add_frame()

    @abstractmethod
    def start(self):
        """To start the backend to serve"""
        with self._hires_lock:
            self._unavailable = None

        self._mode_machine.start()
        super().start()

    @abstractmethod
    def stop(self):
        """To stop the backend to serve"""
        # first wake up everybody waiting for images, so they do not need to wait for their timeout
        self._reject_requests(BackendNotRunning(f"{self} stopped"))
        for lores_data in self._lores_data:
            with lores_data.condition:
                lores_data.condition.notify_all()

        self._mode_machine.stop()
        super().stop()

    def _run(self):
        super()._run()

        if not self._started:
            # neither stopped nor recovering, but failed permanently
            self._reject_requests(RuntimeError(f"{self} failed permanently"))

    def _report_crash(self, exc: Exception):
        super()._report_crash(exc)

        # The capture in progress is lost. Requests still in the queue are kept, they are processed if the backend recovers in time.
        with self._hires_lock:
            req, self._active_request = self._active_request, None
        if req:
            req.fail(exc)

    def _reject_requests(self, reason: Exception):
        """fail all open and future requests until started again"""
        with self._hires_lock:
            self._unavailable = reason
            requests = [*self._hires_queue, *([self._active_request] if self._active_request else [])]
            self._hires_queue.clear()
            self._active_request = None

        for req in requests:
            req.fail(reason)

    def _submit_request(self, req: StillRequest | MulticamRequest):
        with self._hires_lock:
            unavailable = self._unavailable
            replaced_req = None
            if not unavailable:
                replaced_req = self._hires_queue.popleft() if self._hires_queue else None
                self._hires_queue.append(req)

        if unavailable:
            req.fail(unavailable)
        if replaced_req:
            replaced_req.fail(RuntimeError("replaced by a newer capture request"))

    def _next_request(self) -> StillRequest | MulticamRequest | None:
        """Called by the backends to get the next request. The previous request needs to be completed, otherwise it is considered as failed."""
        with self._hires_lock:
            previous_req = self._active_request
            req = self._active_request = self._hires_queue.popleft() if self._hires_queue else None

        if previous_req:
            previous_req.fail(RuntimeError("the camera did not deliver an image"))

        return req

    def wait_for_multicam_files(self) -> list[Path]:
        if self._num_subdevices < 2:
            raise RuntimeError(f"cannot get multicam files as {self} has only {self._num_subdevices} subdevices but needs at least 2.")

        req = MulticamRequest(uuid.uuid4())

        self._mode_machine.request_still()

        self._submit_request(req)
        req.wait(timeout=8)

        filepaths = req.result_files
        assert filepaths

        for filepath in filepaths:
            set_exif_orientation(filepath, self._orientation)

        return filepaths

    def _default_still_subdevice(self) -> int:
        return 0

    def _default_video_subdevice(self) -> int:
        return 0

    def wait_for_still_file(self, index_subdevice: int | None = None) -> Path:
        subdevice = self._default_still_subdevice() if index_subdevice is None else index_subdevice
        req = StillRequest(uuid.uuid4(), subdevice_index=subdevice)

        self._mode_machine.request_still()

        self._submit_request(req)
        req.wait(timeout=self._still_wait_timeout())

        filepath = req.result_file
        assert filepath

        set_exif_orientation(filepath, self._orientation)

        return filepath

    def _still_wait_timeout(self) -> float:
        return 8.0

    def _raise_if_stopped(self):
        if isinstance(self._unavailable, BackendNotRunning):
            raise BackendNotRunning(str(self._unavailable))

    def wait_for_lores_image(self, index_subdevice: int | None = None) -> bytes:
        subdevice = self._default_video_subdevice() if index_subdevice is None else index_subdevice

        if not (0 <= subdevice < len(self._lores_data)):
            raise RuntimeError(f"streaming from subdevice={subdevice} not possible because there are only {len(self._lores_data)} available.")

        self._mode_machine.request_video()

        with self._lores_data[subdevice].condition:
            self._raise_if_stopped()
            received = self._lores_data[subdevice].condition.wait(timeout=2.0)
            self._raise_if_stopped()
            if not received:
                raise TimeoutError("timeout receiving frames")

            img = self._lores_data[subdevice].data

            img = set_exif_orientation(img, self._orientation)

            return img

    @abstractmethod
    def setup_resource(self):
        """subclasses need to call super().setup_resource()"""
        # setup runs on start and on each recovery, so init and mode settings have to be applied again.
        self._mode_machine.reinitialize()

    @abstractmethod
    def teardown_resource(self):
        pass

    @abstractmethod
    def run_service(self):
        pass
