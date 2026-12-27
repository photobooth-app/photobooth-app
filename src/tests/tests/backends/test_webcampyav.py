import errno
import io
import logging
import sys
from collections.abc import Generator
from fractions import Fraction
from types import SimpleNamespace
from typing import Literal
from unittest.mock import MagicMock

import av
import av.error
import numpy as np
import pytest
from av.video.reformatter import ColorRange, VideoReformatter
from PIL import Image

from photobooth.services.backends import webcampyav
from photobooth.services.backends.webcampyav import (
    PyavPreviewPicture,
    PyavRawStillPicture,
    StreamFormat,
    WebcamPyavDriver,
    encode_preview_frame,
)
from photobooth.services.camera.driver import DiscoveredCamera, JpegPicture, Mode
from photobooth.services.camera.loop import CameraLoop
from photobooth.services.camera.session import CameraSession
from photobooth.services.config.groups.cameras import GroupCameraPyav
from photobooth.utils.exceptions import CameraConfigError

from ..util import assert_discovery_does_not_disturb, connected_camera, running_session, wait_until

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
        self.size = len(data)

    def __bytes__(self):
        return self.data


@pytest.mark.parametrize("platform,size", [("win32", "16M"), ("linux", None)])
def test_directshow_buffer_is_enlarged(platform: str, size: str | None, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(webcampyav.sys, "platform", platform)

    assert WebcamPyavDriver(GroupCameraPyav())._options().get("rtbufsize") == size


@pytest.mark.parametrize("offset", [0.165, 2.5])  # both seen on one machine
def test_windows_device_time_is_put_on_the_clock_of_the_app(offset: float, monkeypatch: pytest.MonkeyPatch):
    captured = [100.0, 100.1, 100.2, 100.3, 100.4, 100.5]
    read = [100.0, 100.1, 100.2, 100.55, 100.55, 100.55]  # the reader stalled, three pictures waited in the buffer
    now = [0.0]
    monkeypatch.setattr(webcampyav.sys, "platform", "win32")
    monkeypatch.setattr(webcampyav.time, "monotonic", lambda: now[0])
    driver = WebcamPyavDriver(GroupCameraPyav())

    timestamps = []
    for capture_time, read_time in zip(captured, read, strict=True):
        now[0] = read_time
        packet = MagicMock(pts=round((capture_time - offset) * 10_000_000), time_base=Fraction(1, 10_000_000))
        timestamps.append(driver._timestamp(packet))

    assert timestamps == pytest.approx(captured)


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


@pytest.mark.parametrize("factor", [1, 2])
def test_rejected_frame_reopens_camera(monkeypatch: pytest.MonkeyPatch, factor: Literal[1, 2]):
    opened = _fake_open(monkeypatch, _FakeInput(b"not a jpeg"), _FakeInput(_jpeg((320, 240))))

    with running_session(WebcamPyavDriver(GroupCameraPyav(preview_resolution_reduce_factor=factor))) as (session, loop):
        frame = loop.run(session.next_frame(None, None, 5), timeout=10)

        assert len(opened) == 2
        assert opened[0].closed
        with Image.open(io.BytesIO(frame.data)) as img:
            assert img.size == (320 // factor, 240 // factor)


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


def test_preview_continues_in_still_mode(monkeypatch: pytest.MonkeyPatch):
    opened = _fake_open(monkeypatch, _FakeInput(_jpeg((320, 240))))
    with running_session(WebcamPyavDriver(GroupCameraPyav(preview_resolution_reduce_factor=2))) as (session, loop):
        session.prepare_still()
        frame = loop.run(session.next_frame(None, None, 5), timeout=10)
        assert session.stats().mode == "still"
        with Image.open(io.BytesIO(frame.data)) as img:
            assert img.size == (160, 120)

        path = loop.run(session.capture_still(None), timeout=10)
        try:
            with Image.open(path) as img:
                assert img.size == (320, 240)
        finally:
            path.unlink()
        loop.run(session.next_frame(None, None, 5), timeout=10)
        assert session.stats().mode == "still"
        assert len(opened) == 1


def test_preview_offers_every_packet(monkeypatch: pytest.MonkeyPatch):
    _fake_open(monkeypatch, _FakeInput(b"jpeg"))
    driver = WebcamPyavDriver(GroupCameraPyav())
    driver.set_mode(Mode.PREVIEW)

    pictures = [driver.read_preview(1.0) for _ in range(7)]

    assert all(picture is not None for picture in pictures)


def test_empty_packet_is_no_picture(monkeypatch: pytest.MonkeyPatch):
    # v4l2 delivers one when the camera is unplugged, and now and then a damaged one
    jpeg = _jpeg((320, 240))
    camera = _FakeInput(jpeg)
    monkeypatch.setattr(camera, "demux", lambda stream: (_Packet(data) for data in (jpeg, b"", jpeg)))  # the first is dropped on opening
    _fake_open(monkeypatch, camera)
    driver = WebcamPyavDriver(GroupCameraPyav())
    driver.set_mode(Mode.STILL)

    assert driver.capture_still(0).to_jpeg() == jpeg


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (av.error.FileNotFoundError(errno.ENOENT, "No such file or directory"), "not found, is it plugged in?"),
        (av.error.OSError(errno.EIO, "I/O error"), "not plugged in"),  # Windows does not tell that it is missing
    ],
)
def test_camera_that_cannot_be_opened(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, error: Exception, message: str):
    monkeypatch.setattr(av, "open", MagicMock(side_effect=error))
    driver = WebcamPyavDriver(GroupCameraPyav())

    with pytest.raises(type(error)):
        driver.set_mode(Mode.PREVIEW)

    assert message in caplog.text


def test_mjpeg_photo_is_passed_through(monkeypatch: pytest.MonkeyPatch):
    jpeg = _jpeg((320, 240))
    _fake_open(monkeypatch, _FakeInput(jpeg))
    driver = WebcamPyavDriver(GroupCameraPyav())
    driver.set_mode(Mode.STILL)

    picture = driver.capture_still(0)

    assert isinstance(picture, JpegPicture)
    assert picture.to_jpeg() == jpeg


def test_unscaled_mjpeg_preview_skips_decoding(monkeypatch: pytest.MonkeyPatch):
    jpeg = _jpeg((64, 48))
    stream = StreamFormat("mjpeg", 64, 48, "yuvj420p", ColorRange.JPEG)
    decode = MagicMock()
    monkeypatch.setattr(webcampyav, "decode_packet", decode)

    monkeypatch.setattr(webcampyav, "_scaled_mjpeg_preview", MagicMock(side_effect=AssertionError))
    assert PyavPreviewPicture(jpeg, stream, reduce_factor=1).to_jpeg() is jpeg
    decode.assert_not_called()


@pytest.mark.parametrize("factor", [2, 4, 8])
@pytest.mark.parametrize("color_range", [ColorRange.JPEG, ColorRange.UNSPECIFIED])
def test_scaled_mjpeg_preview_uses_packet_dimensions_without_pyav(monkeypatch: pytest.MonkeyPatch, factor: int, color_range: ColorRange):
    stream = StreamFormat("mjpeg", 320, 240, "yuvj420p", color_range)
    monkeypatch.setattr(webcampyav, "decode_packet", MagicMock(side_effect=AssertionError))
    picture = PyavPreviewPicture(_jpeg((128, 96)), stream, factor)
    with Image.open(io.BytesIO(picture.to_jpeg())) as img:
        assert img.size == (128 // factor, 96 // factor)
        assert img.getpixel((0, 0)) == pytest.approx((10, 20, 30), abs=3)


@pytest.mark.parametrize("operation", ["decode_jpeg_header", "decode_jpeg", "encode_jpeg"])
def test_mjpeg_preview_retries_with_pyav(monkeypatch: pytest.MonkeyPatch, operation: str):
    stream = StreamFormat("mjpeg", 64, 48, "yuvj420p", ColorRange.JPEG)
    failure = MagicMock(side_effect=ValueError("unsupported JPEG"))
    monkeypatch.setattr(webcampyav.simplejpeg, operation, failure)
    with Image.open(io.BytesIO(PyavPreviewPicture(_jpeg((64, 48)), stream, 2).to_jpeg())) as img:
        assert img.size == (32, 24)
    failure.assert_called_once()


@pytest.mark.parametrize("size,color_range", [((642, 482), ColorRange.JPEG), ((640, 480), ColorRange.MPEG)])
def test_mjpeg_preview_uses_pyav_for_even_rounding_or_limited_range(monkeypatch: pytest.MonkeyPatch, size: tuple[int, int], color_range: ColorRange):
    stream = StreamFormat("mjpeg", *size, "yuvj420p", color_range)
    monkeypatch.setattr(webcampyav.simplejpeg, "decode_jpeg", MagicMock(side_effect=AssertionError))
    with Image.open(io.BytesIO(PyavPreviewPicture(_jpeg(size), stream, 2).to_jpeg())) as img:
        assert img.size == (320, 240)


@pytest.mark.parametrize(
    ("stream", "data"),
    [
        (StreamFormat("rawvideo", 64, 48, "yuyv422", ColorRange.MPEG), bytes([128]) * (64 * 48 * 2)),
        (StreamFormat("mjpeg", 64, 48, "yuvj420p", ColorRange.JPEG), _jpeg((64, 48))),
    ],
)
def test_pictures_are_converted(stream: StreamFormat, data: bytes):
    video = PyavPreviewPicture(data, stream, reduce_factor=2).to_video_frame()
    assert (video.width, video.height, video.format.name) == (32, 24, "yuv420p")
    assert video.color_range == ColorRange.MPEG

    for picture, size in ((PyavPreviewPicture(data, stream, reduce_factor=2), (32, 24)), (PyavRawStillPicture(data, stream), (64, 48))):
        with Image.open(io.BytesIO(picture.to_jpeg())) as img:
            assert img.size == size


@pytest.mark.parametrize(
    ("color_range", "grays"),
    [(ColorRange.JPEG, (16, 235)), (ColorRange.MPEG, (0, 255)), (ColorRange.UNSPECIFIED, (0, 255))],  # JPEG is the full range
)
def test_raw_pictures_keep_the_color_range(color_range: ColorRange, grays: tuple[int, int]):
    stream = StreamFormat("rawvideo", 64, 48, "yuyv422", color_range, codec_tag="YUY2")

    for luma, gray in zip((16, 235), grays, strict=True):
        data = bytes([luma, 128]) * (64 * 48)

        for picture in (PyavPreviewPicture(data, stream, reduce_factor=1), PyavRawStillPicture(data, stream)):
            with Image.open(io.BytesIO(picture.to_jpeg())) as img:
                assert img.convert("L").getpixel((32, 24)) == pytest.approx(gray, abs=3)


def _raw_red_above_blue(layout: str) -> bytes:
    """64x48, the upper half is red, the lower half is blue"""
    rgb = np.zeros((48, 64, 3), dtype=np.uint8)
    rgb[:24], rgb[24:] = (200, 40, 40), (40, 40, 200)

    if layout == "bgr24 bottom up":
        return rgb[::-1, :, ::-1].tobytes()

    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
    if layout in ("yuyv422", "uyvy422"):
        yuyv = frame.reformat(format="yuyv422").to_ndarray()
        return (yuyv if layout == "yuyv422" else yuyv[..., ::-1]).tobytes()

    y, u, v = np.split(frame.reformat(format="yuv420p").to_ndarray().reshape(-1), [64 * 48, 64 * 48 * 5 // 4])
    if layout == "nv12":
        return y.tobytes() + np.stack([u, v], axis=1).tobytes()
    assert layout == "yv12"
    return y.tobytes() + v.tobytes() + u.tobytes()


@pytest.mark.parametrize(
    ("layout", "pix_fmt", "codec_tag", "extradata"),
    [
        ("yuyv422", "yuyv422", "YUY2", None),
        ("uyvy422", "uyvy422", "UYVY", None),
        ("nv12", "nv12", "NV12", None),
        ("yv12", "yuv420p", "YV12", None),  # u and v are swapped, only the tag tells
        ("bgr24 bottom up", "bgr24", "\0\0\0\0", b"BottomUp\0"),  # dshow, only the extradata tells
    ],
)
def test_raw_stream_has_correct_colors_and_orientation(
    layout: str, pix_fmt: str, codec_tag: str, extradata: bytes | None, monkeypatch: pytest.MonkeyPatch
):
    fake_input = _FakeInput(_raw_red_above_blue(layout), codec_name="rawvideo")
    context = fake_input.streams.video[0].codec_context
    context.width, context.height, context.pix_fmt, context.color_range = 64, 48, pix_fmt, ColorRange.UNSPECIFIED
    context.codec_tag, context.extradata = codec_tag, extradata
    _fake_open(monkeypatch, fake_input)
    driver = WebcamPyavDriver(GroupCameraPyav(preview_resolution_reduce_factor=1))
    driver.set_mode(Mode.PREVIEW)

    for picture in (driver.read_preview(1.0), driver.capture_still(0)):
        assert picture
        if isinstance(picture, PyavPreviewPicture):
            video = picture.to_video_frame().to_ndarray(format="rgb24")
            assert tuple(video[8, 32].tolist()) == pytest.approx((200, 40, 40), abs=8)
            assert tuple(video[40, 32].tolist()) == pytest.approx((40, 40, 200), abs=8)
        with Image.open(io.BytesIO(picture.to_jpeg())) as img:
            assert img.getpixel((32, 8)) == pytest.approx((200, 40, 40), abs=8)
            assert img.getpixel((32, 40)) == pytest.approx((40, 40, 200), abs=8)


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


def test_discover_uses_the_names_of_the_system_on_mac(monkeypatch: pytest.MonkeyPatch):
    output = "Camera:\n\n    HD Webcam:\n\n      Model ID: HD Webcam\n      Unique ID: 0x123\n\n    OBS Camera:\n\n      Unique ID: 1\n"
    monkeypatch.setattr(webcampyav.sys, "platform", "darwin")
    monkeypatch.setattr(webcampyav.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(stdout=output))

    cameras = WebcamPyavDriver.discover()

    assert cameras[0] == DiscoveredCamera(value="HD Webcam", label="HD Webcam")
    assert len(cameras) == 2


def test_discover_uses_the_names_of_directshow_on_windows(monkeypatch: pytest.MonkeyPatch):
    devices = [
        SimpleNamespace(description="Surface Camera Front", media_types=["video"]),
        SimpleNamespace(description="OBS Virtual Camera", media_types=["video"]),
        SimpleNamespace(description="Microphone", media_types=["audio"]),
    ]
    monkeypatch.setattr(webcampyav.sys, "platform", "win32")
    monkeypatch.setattr(av, "enumerate_input_devices", lambda format_name: devices)

    cameras = WebcamPyavDriver.discover()

    assert [camera.value for camera in cameras] == ["OBS Virtual Camera", "Surface Camera Front"]


def test_discover_finds_nothing_if_directshow_fails_on_windows(monkeypatch: pytest.MonkeyPatch):
    def enumerate_input_devices(format_name: str):
        raise av.error.OSError(errno.EIO, "I/O error")

    monkeypatch.setattr(webcampyav.sys, "platform", "win32")
    monkeypatch.setattr(av, "enumerate_input_devices", enumerate_input_devices)

    assert WebcamPyavDriver.discover() == []


@pytest.mark.parametrize(
    "platform,pixel_format,option,value",
    [
        ("linux", "auto", "input_format", "mjpeg"),
        ("linux", "nv12", "input_format", "nv12"),
        ("win32", "nv12", "pixel_format", "nv12"),
        ("win32", "auto", "pixel_format", None),  # dshow cannot be asked for mjpeg
        pytest.param(
            *("win32", "mjpeg", "pixel_format", None),
            marks=pytest.mark.skipif(sys.platform == "darwin", reason="the settings on macOS do not offer mjpeg"),
        ),
    ],
)
def test_pixel_format_is_requested(
    platform: str, pixel_format: Literal["auto", "mjpeg", "nv12"], option: str, value: str | None, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(webcampyav.sys, "platform", platform)

    options = WebcamPyavDriver(GroupCameraPyav(pixel_format=pixel_format))._options()

    assert options.get(option) == value
    assert set(options) <= {"video_size", "rtbufsize", option}


@pytest.mark.parametrize(
    "platform,device,expected",
    [
        ("linux", "0", "/dev/video0"),
        ("linux", "/dev/video2", "/dev/video2"),
        ("darwin", "0", "0"),
        ("win32", "HD Webcam", "video=HD Webcam"),
    ],
)
def test_device_name(platform: str, device: str, expected: str, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(webcampyav.sys, "platform", platform)

    assert WebcamPyavDriver(GroupCameraPyav(device_identifier=device))._device_name_platform() == expected


## tests with a camera


@pytest.fixture(scope="module")
def webcam_pyav() -> Generator[tuple[CameraSession, CameraLoop]]:
    # select a low resolution that all cameras are capable of
    config = GroupCameraPyav(device_identifier=connected_camera(WebcamPyavDriver), cam_resolution_width=640, cam_resolution_height=480)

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


def test_discover_while_streaming(webcam_pyav: tuple[CameraSession, CameraLoop]):
    session, loop = webcam_pyav
    assert isinstance(session.driver, WebcamPyavDriver)

    assert_discovery_does_not_disturb(session, loop, session.driver._config.device_identifier)
