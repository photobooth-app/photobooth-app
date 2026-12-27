import io
import threading
import time
import weakref
from pathlib import Path
from unittest.mock import MagicMock

import av
import numpy as np
import piexif
import pytest
from PIL import Image, ImageOps

from photobooth.services.camera.driver import JpegPicture
from photobooth.services.camera.framehub import SourceFrame
from photobooth.services.camera.video import prepare_video_frame
from photobooth.services.recorder.video import SoftwareVideoRecorder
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

    monkeypatch.setattr(recorder, "START_TIMEOUT", 0.05)

    with pytest.raises(RuntimeError, match="did not start within timeout"):
        recorder.start_recording(video_framerate=15)

    unblock.set()
    # Second attempt must not stay wedged with "cannot start two records at the same time!"
    jpeg = _make_jpeg_bytes((64, 48))
    source.side_effect = frame_source(lambda: jpeg)
    monkeypatch.setattr(recorder, "START_TIMEOUT", 2.0)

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
    pictures = [_make_jpeg_bytes((64, 48))] * 5 + [b"broken"] * 10

    def get_jpeg():
        time.sleep(0.02)
        return pictures.pop(0)

    recorder = SoftwareVideoRecorder(frame_source(get_jpeg), "MockCamera")

    with pytest.raises(RecordingFailed, match="InvalidDataError"):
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


@pytest.mark.parametrize("orientation", range(1, 9))
def test_video_orientation_matches_preview(orientation: int):
    # Non-square planes with row padding exercise both rotations and mirrors.
    pixels = np.arange(66 * 42 * 3 // 2, dtype=np.uint8).reshape(63, 66)
    frame = av.VideoFrame.from_ndarray(pixels, format="yuv420p")
    frame.color_range = 1
    video = prepare_video_frame(frame, orientation)
    for src, dst in zip(frame.planes, video.planes, strict=True):
        original = np.frombuffer(src, np.uint8).reshape(src.height, src.line_size)[:, : src.width]
        image = Image.fromarray(original)
        image.getexif()[274] = orientation
        expected = np.asarray(ImageOps.exif_transpose(image))
        actual = np.frombuffer(dst, np.uint8).reshape(dst.height, dst.line_size)[:, : dst.width]
        np.testing.assert_array_equal(actual, expected)


@pytest.mark.usefixtures("_in_tmp_path")
def test_recorder_limits_before_conversion_and_uses_capture_times():
    jpeg = _make_jpeg_bytes((64, 48))
    converted = []
    done = threading.Event()
    release = threading.Event()

    class Picture(JpegPicture):
        def to_video_frame(self) -> av.VideoFrame:
            converted.append(self.timestamp)
            return super().to_video_frame()

    def source(after: int | None) -> SourceFrame:
        seq = 0 if after is None else after + 1
        if seq == 27:
            done.set()
            release.wait(5)
        return SourceFrame(Picture(jpeg, timestamp=min(seq, 26) / 25), seq, 1)

    recorder = SoftwareVideoRecorder(source, "MockCamera")
    path = recorder.start_recording(15)
    try:
        assert done.wait(5)
    finally:
        release.set()
        recorder.stop_recording()

    # One sizing frame, a sync frame, then 25 source pictures over one second.
    assert len(converted) == 16
    with av.open(path) as container:
        frames = list(container.decode(video=0))
        assert len(frames) == 15
        assert sum(frame.key_frame for frame in frames) == 1
        assert [frame.time for frame in frames] == pytest.approx([ts - 1 / 25 for ts in converted[1:]], abs=0.00002)


@pytest.mark.usefixtures("_in_tmp_path")
def test_recorder_releases_startup_pictures():
    jpeg = _make_jpeg_bytes((64, 48))
    startup = []
    recording = threading.Event()
    release = threading.Event()

    def source(after: int | None) -> SourceFrame:
        seq = 0 if after is None else after + 1
        picture = JpegPicture(jpeg, timestamp=seq / 25)
        if seq < 2:
            startup.append(weakref.ref(picture))
        else:
            recording.set()
            release.wait(5)
        return SourceFrame(picture, seq, 1)

    recorder = SoftwareVideoRecorder(source, "MockCamera")
    recorder.start_recording(25)
    try:
        assert recording.wait(5)
        assert len(startup) == 2
        assert all(ref() is None for ref in startup)
    finally:
        release.set()
        recorder.stop_recording()


def test_after_shot_failure_does_not_leave_recorder_running(monkeypatch):
    from photobooth.services import acquisition

    service = acquisition.AcquisitionService()
    recorder = MagicMock()
    service._recorder = recorder
    plugins = MagicMock()
    plugins.hook.acq_after_shot.side_effect = RuntimeError("broken plugin")
    monkeypatch.setattr(acquisition, "pluggy_pm", plugins)
    recorder.stop_recording.return_value = True
    assert service.stop_recording() is True
    recorder.stop_recording.assert_called_once()


def test_shutdown_closes_cameras_even_when_recorder_fails():
    from photobooth.services.acquisition import AcquisitionService

    service = AcquisitionService()
    recorder = MagicMock()
    recorder.stop_recording.side_effect = RecordingFailed("timeout")
    service._recorder = recorder
    camera = MagicMock()
    service._cameras[MagicMock()] = camera
    service.stop()
    recorder.release_microphone.assert_called_once()
    recorder.stop_recording.assert_called_once()
    camera.stop.assert_called_once()
