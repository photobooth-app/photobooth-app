"""Failed captures have to be reported to the waiting caller immediately instead running into its timeout."""

import io
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import av
import pytest
from PIL import Image

from photobooth.services.backends.abstractbackend import AbstractBackend, StillRequest
from photobooth.services.backends.encoder.video import SoftwareVideoRecorder
from photobooth.services.backends.olympus import OlympusBackend
from photobooth.services.config.groups.cameras import GroupCameraGphoto2, GroupCameraOlympus
from photobooth.utils.exceptions import BackendNotRunning
from photobooth.utils.resilientservice import PermanentFault

from ..util import wait_until


class _Backend(AbstractBackend):
    """calls on_request for each request"""

    def __init__(self, on_request: Callable[[StillRequest], None]):
        super().__init__(orientation="1: 0°", num_subdevices=1, idle_timeout=None)
        self._retry_delay = 0.01
        self._on_request = on_request

    def start(self):
        super().start()

    def stop(self):
        super().stop()

    def setup_resource(self):
        pass

    def teardown_resource(self):
        pass

    def run_service(self):
        while not self._stop_event.wait(0.01):
            req = self._next_request()
            if req:
                assert isinstance(req, StillRequest)
                self._on_request(req)

    def _handle_switchmode_init(self):
        pass

    def _handle_switchmode_standby(self):
        pass

    def _handle_switchmode_video_mode(self):
        pass

    def _handle_switchmode_still_mode(self):
        pass


class _Caller:
    """runs the blocking call in a thread and stores the exception"""

    def __init__(self, fn: Callable[[], object]):
        self.exc: Exception | None = None
        self._fn = fn
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        try:
            self._fn()
        except Exception as exc:
            self.exc = exc

    def result(self) -> Exception | None:
        self._thread.join(timeout=1.5)  # shorter than all the timeouts of the backends
        assert not self._thread.is_alive(), "caller is still waiting"
        return self.exc


def _raise(exc: Exception):
    raise exc


@pytest.mark.parametrize(
    ("on_request", "message"),
    [
        (lambda req: req.fail(RuntimeError("no focus")), "no focus"),
        (lambda req: _raise(RuntimeError("usb gone")), "usb gone"),
        (lambda req: _raise(PermanentFault("unsupported")), "unsupported"),
        (lambda req: None, "did not deliver an image"),
    ],
    ids=["reported", "crash", "permanent", "ignored"],
)
def test_failure_is_reported_immediately(on_request, message: str):
    backend = _Backend(on_request)
    backend.start()
    try:
        exc = _Caller(backend.wait_for_still_file).result()
        assert isinstance(exc, RuntimeError)
        assert message in str(exc)
    finally:
        backend.stop()


def test_new_requests_fail_after_permanent_failure_until_restarted():
    backend = _Backend(lambda req: _raise(PermanentFault("unsupported")))
    backend.start()
    _Caller(backend.wait_for_still_file).result()
    assert wait_until(lambda: backend._unavailable is not None)

    assert "failed permanently" in str(_Caller(backend.wait_for_still_file).result())

    backend._on_request = lambda req: req.fail(RuntimeError("alive again"))
    backend.start()
    try:
        assert "alive again" in str(_Caller(backend.wait_for_still_file).result())
    finally:
        backend.stop()


def test_queued_request_survives_crash():
    backend = _Backend(lambda req: None)
    req = StillRequest(MagicMock(), subdevice_index=0)
    backend._submit_request(req)

    backend._report_crash(RuntimeError("preview failed"))

    assert req.error is None
    assert backend._next_request() is req


def test_replaced_request_fails():
    backend = _Backend(lambda req: None)
    first, second = (StillRequest(MagicMock(), subdevice_index=0) for _ in range(2))
    backend._submit_request(first)
    backend._submit_request(second)

    assert "replaced" in str(first.error)
    assert backend._next_request() is second


def test_completed_request_cannot_fail_anymore():
    req = StillRequest(MagicMock(), subdevice_index=0, result_file=Path("image.jpg"))
    req.fail(RuntimeError("late"))
    assert req.error is None
    req.wait(timeout=0)


def test_stop_wakes_up_all_waiting_callers():
    taken = threading.Event()
    backend = _Backend(lambda req: (taken.set(), backend._stop_event.wait(5)))  # type: ignore
    backend.start()
    callers = [_Caller(backend.wait_for_still_file)]
    assert taken.wait(1)
    callers.append(_Caller(backend.wait_for_still_file))  # stays in the queue
    callers.append(_Caller(backend.wait_for_lores_image))
    assert wait_until(lambda: len(backend._hires_queue) == 1)
    time.sleep(0.05)

    backend.stop()
    # also new ones do not wait
    callers.extend([_Caller(backend.wait_for_still_file), _Caller(backend.wait_for_lores_image)])

    for caller in callers:
        assert isinstance(caller.result(), BackendNotRunning)


@pytest.mark.parametrize("failure", ["trigger", "no_jpeg", "download"])
def test_gphoto2_reports_failure(failure: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    gphoto2 = pytest.importorskip("photobooth.services.backends.gphoto2")
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)

    backend = gphoto2.Gphoto2Backend(GroupCameraGphoto2())
    backend._mode_machine = MagicMock()
    backend._mode_machine.active_mode = "standby"
    backend._camera = MagicMock()
    events: list[tuple[int, SimpleNamespace | None]] = [(gphoto2.gp.GP_EVENT_CAPTURE_COMPLETE, None)]
    if failure == "trigger":
        backend._camera.trigger_capture.side_effect = gphoto2.gp.GPhoto2Error(-1)
    elif failure == "download":
        events.insert(0, (gphoto2.gp.GP_EVENT_FILE_ADDED, SimpleNamespace(folder="/", name="image.jpg")))
        backend._camera.file_get.side_effect = gphoto2.gp.GPhoto2Error(-1)
    backend._camera.wait_for_event.side_effect = events

    service = threading.Thread(target=backend.run_service, daemon=True)
    caller = _Caller(backend.wait_for_still_file)
    service.start()
    try:
        exc = caller.result()
        assert isinstance(exc, RuntimeError)
        assert ("no jpeg" in str(exc)) is (failure == "no_jpeg")
        assert list((tmp_path / "tmp").iterdir()) == []
    finally:
        backend._stop_event.set()
        service.join(timeout=2)


@pytest.mark.parametrize("failure", ["unreachable", "no_new_image", "superseded"])
def test_olympus_reports_failure(failure: str, monkeypatch: pytest.MonkeyPatch):
    backend = OlympusBackend(GroupCameraOlympus())
    monkeypatch.setattr(backend, "_connect", lambda: False)
    monkeypatch.setattr(backend, "_stop_liveview", lambda: None)
    if failure == "no_new_image":
        backend._config.capture_timeout = 0
        backend._camera = MagicMock()
        backend._mode_machine = MagicMock()
        monkeypatch.setattr(backend, "_run_bounded", lambda *args, **kwargs: [])

    req = StillRequest(MagicMock(), subdevice_index=0)
    backend._capture_generation = 1
    backend._capture_worker(req, gen=0 if failure == "superseded" else 1)

    message = {"unreachable": "not reachable", "no_new_image": "no new image", "superseded": "aborted"}[failure]
    assert message in str(req.error)


def test_recording_is_finished_properly_if_backend_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32)).save(buffer, format="JPEG")
    backend = _Backend(lambda req: None)
    frames = 0

    def wait_for_lores_image(index_subdevice=None):
        nonlocal frames
        frames += 1
        if frames > 10:
            raise BackendNotRunning("stopped")
        time.sleep(0.01)
        return buffer.getvalue()

    monkeypatch.setattr(backend, "wait_for_lores_image", wait_for_lores_image)
    recorder = SoftwareVideoRecorder(backend)
    file = recorder.start_recording(25)
    assert wait_until(lambda: recorder._thread is None)
    recorder.stop_recording()

    with av.open(file) as video:
        assert len(list(video.decode(video=0))) == 8  # 2 of 10 are used to get in sync
