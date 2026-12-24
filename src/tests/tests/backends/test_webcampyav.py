import errno
import io
import logging
from collections.abc import Generator
from types import SimpleNamespace
from typing import Literal
from unittest.mock import MagicMock

import av
import av.error
import numpy as np
import pytest
from av.video.reformatter import ColorRange, VideoReformatter
from PIL import Image

from photobooth.services.backends.webcampyav import (
    PyavPreviewPicture,
    PyavRawStillPicture,
    StreamFormat,
    WebcamPyavDriver,
    encode_preview_frame,
)
from photobooth.services.camera.driver import JpegPicture, Mode
from photobooth.services.camera.loop import CameraLoop
from photobooth.services.camera.session import CameraSession
from photobooth.services.config.groups.cameras import GroupCameraPyav
from photobooth.utils.enumerate import webcameras
from photobooth.utils.exceptions import CameraConfigError

from ..util import running_session, wait_until

logger = logging.getLogger(name=None)


def _jpeg(size: tuple[int, int]) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, (10, 20, 30)).save(buffer, format="JPEG")
    return buffer.getvalue()


class _Packet:
    pts = None
    time_base = None

    def __init__(self, data: bytes):
        self.data = data

    def __bytes__(self):
        return self.data


class _FakeInput:
    """what av.open returns"""

    def __init__(self, data: bytes | Exception, codec_name: str = "mjpeg"):
        self.data = data
        self.closed = False
        self.streams = SimpleNamespace(
            video=[
                SimpleNamespace(
                    codec_context=SimpleNamespace(
                        codec=SimpleNamespace(name=codec_name), color_range=ColorRange.JPEG, width=320, height=240, pix_fmt="yuvj420p"
                    )
                )
            ]
        )

    def demux(self, stream) -> Generator[_Packet]:
        while True:
            if isinstance(self.data, Exception):
                raise self.data
            yield _Packet(self.data)

    def close(self):
        self.closed = True


def _fake_open(monkeypatch: pytest.MonkeyPatch, *inputs: _FakeInput) -> list[_FakeInput]:
    """av.open returns the inputs one after the other, the last one repeatedly"""
    opened: list[_FakeInput] = []

    def fake_open(*args, **kwargs):
        opened.append(inputs[min(len(opened), len(inputs) - 1)])
        return opened[-1]

    monkeypatch.setattr(av, "open", fake_open)

    return opened


CAMERA_ERRORS = [
    av.error.InvalidDataError(1094995529, "Invalid data found when processing input"),  # damaged mjpeg frame
    av.error.OSError(errno.ENODEV, "No such device"),  # camera unplugged
    av.error.ArgumentError(errno.EINVAL, "Invalid argument"),
]


@pytest.mark.parametrize("error", CAMERA_ERRORS)
def test_read_error_reopens_camera(monkeypatch: pytest.MonkeyPatch, error: Exception):
    good = _FakeInput(_jpeg((320, 240)))
    broken = _FakeInput(_jpeg((320, 240)))
    opened = _fake_open(monkeypatch, broken, good)

    with running_session(WebcamPyavDriver(GroupCameraPyav())) as (session, loop):
        loop.run(session.next_frame(None, None, 5), timeout=10)
        broken.data = error

        assert wait_until(lambda: len(opened) > 1, timeout=5)
        assert broken.closed
        loop.run(session.next_frame(None, None, 5), timeout=10)


def test_rejected_frame_reopens_camera(monkeypatch: pytest.MonkeyPatch):
    opened = _fake_open(monkeypatch, _FakeInput(b"not a jpeg"), _FakeInput(_jpeg((320, 240))))

    with running_session(WebcamPyavDriver(GroupCameraPyav(preview_resolution_reduce_factor=1))) as (session, loop):
        frame = loop.run(session.next_frame(None, None, 5), timeout=10)

        assert len(opened) == 2
        assert opened[0].closed
        with Image.open(io.BytesIO(frame.data)) as img:
            assert img.size == (320, 240)


def test_unsupported_codec_is_a_config_error(monkeypatch: pytest.MonkeyPatch):
    _fake_open(monkeypatch, _FakeInput(b"", codec_name="h264"))
    driver = WebcamPyavDriver(GroupCameraPyav())

    with pytest.raises(CameraConfigError):
        driver.set_mode(Mode.PREVIEW)


def test_standby_closes_the_camera(monkeypatch: pytest.MonkeyPatch):
    opened = _fake_open(monkeypatch, _FakeInput(b"jpeg"))
    driver = WebcamPyavDriver(GroupCameraPyav())
    driver.set_mode(Mode.PREVIEW)
    driver.set_mode(Mode.STILL)
    assert len(opened) == 1  # photo and preview use the same stream

    driver.set_mode(Mode.STANDBY)

    assert opened[0].closed


def test_preview_honors_frame_skip_count(monkeypatch: pytest.MonkeyPatch):
    _fake_open(monkeypatch, _FakeInput(b"jpeg"))
    driver = WebcamPyavDriver(GroupCameraPyav(frame_skip_count=3))
    driver.set_mode(Mode.PREVIEW)

    pictures = [driver.read_preview(1.0) for _ in range(7)]

    assert [picture is not None for picture in pictures] == [True, False, False, True, False, False, True]


def test_mjpeg_photo_is_passed_through(monkeypatch: pytest.MonkeyPatch):
    jpeg = _jpeg((320, 240))
    _fake_open(monkeypatch, _FakeInput(jpeg))
    driver = WebcamPyavDriver(GroupCameraPyav())
    driver.set_mode(Mode.STILL)

    picture = driver.capture_still(0)

    assert isinstance(picture, JpegPicture)
    assert picture.to_jpeg() == jpeg


@pytest.mark.parametrize(
    ("stream", "data"),
    [
        (StreamFormat("rawvideo", 64, 48, "yuyv422", ColorRange.MPEG), bytes([128]) * (64 * 48 * 2)),
        (StreamFormat("mjpeg", 64, 48, "yuvj420p", ColorRange.JPEG), _jpeg((64, 48))),
    ],
)
def test_pictures_are_converted(stream: StreamFormat, data: bytes):
    for picture, size in ((PyavPreviewPicture(data, stream, reduce_factor=2), (32, 24)), (PyavRawStillPicture(data, stream), (64, 48))):
        with Image.open(io.BytesIO(picture.to_jpeg())) as img:
            assert img.size == size


@pytest.mark.parametrize(("reduce_factor", "frame_size", "expected_size"), [(1, (320, 240), (320, 240)), (2, (642, 482), (320, 240))])
def test_encode_preview_frame_uses_actual_even_dimensions(
    reduce_factor: Literal[1, 2, 4, 8], frame_size: tuple[int, int], expected_size: tuple[int, int]
):
    rgb = np.full((frame_size[1], frame_size[0], 3), 120, dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")

    jpeg_bytes = encode_preview_frame(VideoReformatter(), frame, ColorRange.JPEG, reduce_factor)

    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        assert img.size == expected_size


def test_close_without_open():
    driver = WebcamPyavDriver(GroupCameraPyav())
    driver.close()
    driver.close()
    driver._input = MagicMock()
    driver.close()
    assert driver._input is None


## tests with a camera


@pytest.fixture(scope="module")
def webcam_pyav() -> Generator[tuple[CameraSession, CameraLoop]]:
    logger.info("probing for available cameras")
    available = webcameras()
    if not available:
        pytest.skip("no camera found, skipping test")

    logger.info(f"available camera indexes: {available}")
    # select a low resolution that all cameras are capable of
    config = GroupCameraPyav(device_identifier=str(available[0]), cam_resolution_width=640, cam_resolution_height=480)

    with running_session(WebcamPyavDriver(config)) as running:
        yield running


def test_get_images_webcampyav(webcam_pyav: tuple[CameraSession, CameraLoop]):
    session, loop = webcam_pyav

    path = loop.run(session.capture_still(None), timeout=20)
    frame = loop.run(session.next_frame(None, None, 5), timeout=20)

    for image in (path, io.BytesIO(frame.data)):
        with Image.open(image) as img:
            img.verify()
    path.unlink()
