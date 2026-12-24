import io
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock

import av
import piexif
import pytest
from PIL import Image

from photobooth.services.backends.encoder.video import SoftwareVideoRecorder
from photobooth.utils.exceptions import BackendNotRunning

from ..util import frame_source, wait_until


def _make_jpeg_bytes(size: tuple[int, int], orientation: int = 1) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buf, format="JPEG", exif=piexif.dump({"0th": {piexif.ImageIFD.Orientation: orientation}}))
    return buf.getvalue()


def test_software_video_recorder_recovers_after_start_timeout(monkeypatch):
    # First attempt blocks longer than start timeout (2s)
    unblock = threading.Event()

    def slow_frame():
        unblock.wait(timeout=5)
        raise TimeoutError("no frames")

    source = MagicMock(side_effect=frame_source(slow_frame))
    recorder = SoftwareVideoRecorder(source, "MockCamera")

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
    source.side_effect = frame_source(lambda: jpeg)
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

    def frames():
        nonlocal calls
        calls += 1
        if calls == 3:
            raise TimeoutError("transient drop")
        time.sleep(0.01)
        return jpeg

    recorder = SoftwareVideoRecorder(frame_source(frames), "MockCamera")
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


def test_recording_is_finished_properly_if_camera_stops(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)
    buffer = io.BytesIO()
    Image.new("RGB", (32, 32)).save(buffer, format="JPEG")
    frames = 0

    def get_jpeg():
        nonlocal frames
        frames += 1
        if frames > 10:
            raise BackendNotRunning("stopped")
        time.sleep(0.01)
        return buffer.getvalue()

    recorder = SoftwareVideoRecorder(frame_source(get_jpeg), "MockCamera")
    file = recorder.start_recording(25)
    assert wait_until(lambda: recorder._thread is None)
    recorder.stop_recording()

    with av.open(file) as video:
        assert len(list(video.decode(video=0))) == 8  # 2 of 10 are used to get in sync
