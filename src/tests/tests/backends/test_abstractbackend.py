import io
import threading
import time
from collections import deque
from pathlib import Path
from unittest.mock import MagicMock

import av
import piexif
import pytest
from PIL import Image

from photobooth.services.backends.abstractbackend import AbstractBackend, ModeController, MulticamRequest, StillRequest
from photobooth.services.backends.encoder.video import SoftwareVideoRecorder


class _DummyBackend(AbstractBackend):
    def __init__(self, num_subdevices: int = 2):
        super().__init__(orientation="1: 0°", num_subdevices=num_subdevices, idle_timeout=None)
        self.entered_switch = threading.Event()
        self.release_switch = threading.Event()

    def start(self):
        super().start()

    def stop(self):
        super().stop()

    def setup_resource(self):
        super().setup_resource()

    def teardown_resource(self):
        pass

    def run_service(self):
        self._stop_event.wait(timeout=5)

    def _handle_switchmode_init(self):
        pass

    def _handle_switchmode_standby(self):
        pass

    def _handle_switchmode_video_mode(self):
        pass

    def _handle_switchmode_still_mode(self):
        self.entered_switch.set()
        self.release_switch.wait(timeout=5)


def _make_jpeg_bytes(size: tuple[int, int], orientation: int = 1) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format="JPEG", exif=piexif.dump({"0th": {piexif.ImageIFD.Orientation: orientation}}))
    return buf.getvalue()


def test_wait_for_still_and_multicam_do_not_lose_early_notification(tmp_path: Path):
    still_path = tmp_path / "still.jpg"
    still_path.write_bytes(_make_jpeg_bytes((16, 16)))
    mc_paths = [tmp_path / "mc0.jpg", tmp_path / "mc1.jpg"]
    for p in mc_paths:
        p.write_bytes(_make_jpeg_bytes((16, 16)))

    backend = _DummyBackend(num_subdevices=2)

    # Fulfill requests immediately inside queue.append() before wait_for_still_file / wait_for_multicam_files enters req.condition
    original_queue = backend._hires_queue

    class _ImmediateQueue(deque[StillRequest | MulticamRequest]):
        def append(self, req: StillRequest | MulticamRequest):
            original_queue.append(req)
            with req.condition:
                if isinstance(req, StillRequest):
                    req.result_file = still_path
                else:
                    req.result_files = mc_paths
                req.condition.notify_all()

    backend._hires_queue = _ImmediateQueue()

    assert backend.wait_for_still_file() == still_path
    assert backend.wait_for_multicam_files() == mc_paths


def test_mode_controller_releases_int_lock_during_slow_switch():
    backend = _DummyBackend()
    worker = threading.Thread(target=backend._mode_machine.process_switchmode, args=("still",), daemon=True)
    worker.start()

    assert backend.entered_switch.wait(timeout=2)

    # Another thread must be able to request_video and reset_standby_timer while the switch callback is blocked.
    unblocked = threading.Event()

    def external_caller():
        backend._mode_machine.request_video()
        backend._mode_machine.reset_standby_timer()
        _ = backend._mode_machine.is_mode_change_pending
        unblocked.set()

    caller = threading.Thread(target=external_caller, daemon=True)
    caller.start()
    try:
        assert unblocked.wait(timeout=1.0), "ModeController held _int_lock during blocking switchmode I/O"
    finally:
        backend.release_switch.set()
        worker.join(timeout=2)
        caller.join(timeout=2)


def test_recovered_backend_is_configured_again():
    class _CrashOnceBackend(_DummyBackend):
        def __init__(self):
            super().__init__()
            self._retry_delay = 0.01
            self.calls: list[str] = []
            self.runs = 0
            self.recovered = threading.Event()

        def run_service(self):
            self.runs += 1
            self._mode_machine.process_switchmode("video")
            if self.runs == 1:
                raise RuntimeError("camera disconnected")

            self.recovered.set()
            self._stop_event.wait(timeout=5)

        def _handle_switchmode_init(self):
            self.calls.append("init")

        def _handle_switchmode_video_mode(self):
            self.calls.append("video")

    backend = _CrashOnceBackend()
    backend.start()
    try:
        assert backend.recovered.wait(timeout=2)
    finally:
        backend.stop()

    assert backend.calls == ["init", "video", "init", "video"]


def test_mode_controller_stop_does_not_wait_for_monitor_interval():
    controller = ModeController(_DummyBackend(), idle_timeout=10)
    controller.start()
    monitor_thread = controller._monitor_thread
    assert monitor_thread
    time.sleep(0.05)  # let the monitor enter its wait interval

    start = time.monotonic()
    controller.stop()

    assert not monitor_thread.is_alive()
    assert time.monotonic() - start < 0.5


def test_software_video_recorder_recovers_after_start_timeout(monkeypatch):
    backend = MagicMock()
    backend.__class__.__name__ = "MockBackend"

    # First attempt blocks longer than start timeout (2s)
    unblock = threading.Event()

    def slow_frame(_subdevice=None):
        unblock.wait(timeout=5)
        raise TimeoutError("no frames")

    backend.wait_for_lores_image.side_effect = slow_frame
    recorder = SoftwareVideoRecorder(backend)

    # The blocked thread outlives the join, no need to wait the full time for it
    monkeypatch.setattr(recorder, "ABORT_JOIN_TIMEOUT", 0.05)

    # Speed up the start wait timeout via Event.wait monkeypatch
    orig_wait = recorder._capture_started.wait
    monkeypatch.setattr(recorder._capture_started, "wait", lambda timeout=None: orig_wait(timeout=0.05))

    with pytest.raises(RuntimeError, match="did not start within timeout"):
        recorder.start_recording(video_framerate=15)

    unblock.set()
    # Second attempt must not stay wedged with "cannot start two records at the same time!"
    jpeg = _make_jpeg_bytes((64, 48))
    backend.wait_for_lores_image.side_effect = lambda _subdevice=None: jpeg
    monkeypatch.setattr(recorder._capture_started, "wait", orig_wait)

    out_path = recorder.start_recording(video_framerate=15)
    try:
        time.sleep(0.1)
        recorder.stop_recording()
        assert out_path.is_file()
    finally:
        out_path.unlink(missing_ok=True)


def test_software_video_recorder_exif_transpose_odd_dims_and_timeout_recovery():
    # Landscape 65x41 JPEG with EXIF 6 (90° CW) -> transposed portrait 41x65 -> even 40x64
    jpeg = _make_jpeg_bytes((65, 41), orientation=6)
    calls = 0

    def frames(_subdevice=None):
        nonlocal calls
        calls += 1
        if calls == 3:
            raise TimeoutError("transient drop")
        time.sleep(0.01)
        return jpeg

    backend = MagicMock()
    backend.__class__.__name__ = "MockBackend"
    backend.wait_for_lores_image.side_effect = frames

    recorder = SoftwareVideoRecorder(backend)
    out_path = recorder.start_recording(video_framerate=15)
    try:
        time.sleep(0.15)
        recorder.stop_recording()

        with av.open(out_path) as container:
            stream = container.streams.video[0]
            assert stream.codec_context.width == 40
            assert stream.codec_context.height == 64
            decoded = list(container.decode(stream))
            assert len(decoded) >= 2
    finally:
        out_path.unlink(missing_ok=True)
