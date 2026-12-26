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
from photobooth.utils.exceptions import BackendNotRunning, RecordingFailed

from ..util import frame_source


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
        if calls == 1:
            raise TimeoutError("camera waking up")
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


def _record(recorder: SoftwareVideoRecorder, seconds: float):
    recorder.start_recording(video_framerate=15)
    time.sleep(seconds)
    recorder.stop_recording()


def _record_until_it_fails(recorder: SoftwareVideoRecorder):
    """the recorder thread ends by itself on an error, however long the frames before take on a slow machine"""
    recorder.start_recording(video_framerate=15)
    assert recorder._thread
    recorder._thread.join(timeout=10)
    recorder.stop_recording()


@pytest.fixture
def _in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)


@pytest.mark.usefixtures("_in_tmp_path")
@pytest.mark.parametrize("dropout", [TimeoutError, BackendNotRunning])
def test_recording_fails_if_the_camera_drops_out(dropout: type[Exception]):
    jpeg = _make_jpeg_bytes((64, 48))
    calls = 0

    def get_jpeg():
        nonlocal calls
        calls += 1
        if calls == 5:
            raise dropout("camera lost")  # only once: a camera coming back does not save the video
        time.sleep(0.02)
        return jpeg

    recorder = SoftwareVideoRecorder(frame_source(get_jpeg), "MockCamera")

    with pytest.raises(RecordingFailed, match=dropout.__name__):
        _record_until_it_fails(recorder)


@pytest.mark.usefixtures("_in_tmp_path")
def test_error_of_the_recorder_thread_fails_the_recording():
    pictures = [_make_jpeg_bytes((64, 48))] * 5 + [b"broken"]

    def get_jpeg():
        time.sleep(0.02)
        return pictures.pop(0)

    recorder = SoftwareVideoRecorder(frame_source(get_jpeg), "MockCamera")

    with pytest.raises(RecordingFailed, match="UnidentifiedImageError"):
        _record_until_it_fails(recorder)


@pytest.mark.usefixtures("_in_tmp_path")
def test_hanging_recorder_fails_the_recording_and_the_next_one_works(monkeypatch: pytest.MonkeyPatch):
    jpeg = _make_jpeg_bytes((64, 48))
    hang, hanging, unblock = threading.Event(), threading.Event(), threading.Event()

    def get_jpeg():
        if hang.is_set():
            hanging.set()
            unblock.wait(timeout=5)
        time.sleep(0.02)
        return jpeg

    recorder = SoftwareVideoRecorder(frame_source(get_jpeg), "MockCamera")
    monkeypatch.setattr(recorder, "STOP_JOIN_TIMEOUT", 0.1)

    recorder.start_recording(video_framerate=15)
    hung_thread = recorder._thread
    hang.set()
    assert hanging.wait(5)
    try:
        with pytest.raises(RecordingFailed, match="did not finish"):
            recorder.stop_recording()

        hang.clear()
        monkeypatch.setattr(recorder, "STOP_JOIN_TIMEOUT", 10)  # finishing a file takes longer than that on a slow machine
        _record(recorder, 0.2)
    finally:
        unblock.set()
        assert hung_thread
        hung_thread.join(timeout=5)
