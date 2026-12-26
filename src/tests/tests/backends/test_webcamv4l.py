import errno
import io
import itertools
import logging
import time
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy
import pytest
from PIL import Image

try:
    from linuxpy.video.device import BufferFlag, Capability, PixelFormat
    from linuxpy.video.raw import Colorspace, Quantization

    from photobooth.services.backends import webcamv4l
    from photobooth.services.backends.webcamv4l import V4l2RawPicture, WebcamV4lDriver
except ImportError:
    pytest.skip(reason="linuxpy not available", allow_module_level=True)

from photobooth.appconfig import appconfig
from photobooth.services.camera.driver import DiscoveredCamera, JpegPicture, Mode
from photobooth.services.camera.loop import CameraLoop
from photobooth.services.camera.session import CameraSession
from photobooth.services.camera.video import prepare_video_frame
from photobooth.services.config.groups.cameras import GroupCameraV4l2
from photobooth.utils.exceptions import CameraConfigError

from ..util import assert_discovery_does_not_disturb, connected_camera, running_session, wait_until

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


class _FakeFrame(SimpleNamespace):
    def __bytes__(self):
        return self.data


class _FakeCapture:
    """mimics linuxpy's VideoCapture: every stream session yields frames starting from frame_nb 0"""

    def __init__(self, flags=lambda frame_nb: BufferFlag(0)):
        self.flags = flags
        self.formats: list[tuple[int, int]] = []
        self.streaming = False

    def open(self):
        self.streaming = True

    def close(self):
        self.streaming = False

    def __iter__(self):
        for frame_nb in itertools.count():
            time.sleep(0.005)
            width, height = self.formats[-1]
            data = f"{width}x{height} frame {frame_nb}".encode()
            yield _FakeFrame(frame_nb=frame_nb, flags=self.flags(frame_nb), timestamp=0.0, data=data, width=width, height=height)

    def set_format(self, width, height, fourcc):
        assert not self.streaming, "the format cannot be changed while streaming"
        self.formats.append((width, height))


def _driver(monkeypatch: pytest.MonkeyPatch, capture: _FakeCapture, **config) -> WebcamV4lDriver:
    driver = WebcamV4lDriver(GroupCameraV4l2(**config))
    driver._device = MagicMock()
    driver._capture = capture  # ty: ignore[invalid-assignment]

    def set_format(width, height):
        capture.set_format(width, height, "MJPG")
        driver._fmt_pixel_format = PixelFormat.MJPEG

    monkeypatch.setattr(driver, "_set_format", set_format)
    monkeypatch.setattr(driver, "_wait_readable", lambda timeout: True)

    return driver


@pytest.mark.parametrize(("switch_to_hires", "expected"), [(True, "3840x2160 frame 3"), (False, "1920x1080 frame 1")])
def test_still_uses_the_configured_resolution(monkeypatch: pytest.MonkeyPatch, switch_to_hires: bool, expected: str):
    capture = _FakeCapture()
    driver = _driver(
        monkeypatch,
        capture,
        CAM_RESOLUTION_WIDTH=1920,
        CAM_RESOLUTION_HEIGHT=1080,
        HIRES_CAM_RESOLUTION_WIDTH=3840,
        HIRES_CAM_RESOLUTION_HEIGHT=2160,
        switch_to_high_resolution_for_stills=switch_to_hires,
    )

    # camera is streaming the preview, then a photo is taken
    driver.set_mode(Mode.PREVIEW)
    while driver.read_preview(1.0) is None:
        pass
    driver.set_mode(Mode.STILL)
    picture = driver.capture_still(0)

    assert isinstance(picture, JpegPicture)
    assert picture.data == expected.encode()
    assert not capture.streaming


@pytest.mark.parametrize(("width", "height"), [(1280, 480), (640, 720)])
def test_preview_requires_both_dimensions_to_match(width: int, height: int):
    driver = WebcamV4lDriver(GroupCameraV4l2(HIRES_CAM_RESOLUTION_WIDTH=width, HIRES_CAM_RESOLUTION_HEIGHT=height))
    assert not driver.can_preview_in_still_mode


@pytest.mark.parametrize(("switch_to_hires", "width", "height", "first_frame"), [(False, 1920, 1080, 1), (True, 640, 480, 3)])
def test_same_resolution_restarts_only_at_capture(monkeypatch: pytest.MonkeyPatch, switch_to_hires: bool, width: int, height: int, first_frame: int):
    capture = _FakeCapture()
    driver = _driver(
        monkeypatch,
        capture,
        switch_to_high_resolution_for_stills=switch_to_hires,
        HIRES_CAM_RESOLUTION_WIDTH=width,
        HIRES_CAM_RESOLUTION_HEIGHT=height,
    )
    assert driver.can_preview_in_still_mode
    driver.set_mode(Mode.PREVIEW)
    for _ in range(5):
        driver.read_preview(1.0)
    driver.set_mode(Mode.STILL)
    assert capture.streaming
    assert driver.capture_still(0).to_jpeg() == f"640x480 frame {first_frame}".encode()
    assert not capture.streaming

    driver.read_preview(1.0)
    driver.set_mode(Mode.PREVIEW)
    assert capture.streaming
    assert capture.formats == [(640, 480)]
    driver.close()


def test_preview_limiter_only_counts_valid_frames_and_resets_after_capture(monkeypatch: pytest.MonkeyPatch):
    capture = _FakeCapture(flags=lambda frame_nb: BufferFlag.ERROR if frame_nb == 1 else BufferFlag(0))
    driver = _driver(monkeypatch, capture, framerate=5, switch_to_high_resolution_for_stills=False)
    driver.set_mode(Mode.PREVIEW)

    with patch("photobooth.services.camera.framerate.time.monotonic_ns", return_value=0) as clock:
        assert driver.read_preview(1.0) is None  # flushed
        assert driver.read_preview(1.0) is None  # corrupt
        assert driver.read_preview(1.0) is not None
        clock.return_value = 100_000_000
        driver.set_mode(Mode.STILL)  # same stream, the limiter keeps its deadline
        assert driver.read_preview(1.0) is None
        clock.return_value = 200_000_000
        assert driver.read_preview(1.0) is not None

        assert driver.capture_still(0).to_jpeg() == b"640x480 frame 2"
        assert driver.read_preview(1.0) is None
        assert driver.read_preview(1.0) is None
        assert driver.read_preview(1.0) is not None  # first valid frame of the new stream
    driver.close()


def test_still_skips_corrupted_frames(monkeypatch: pytest.MonkeyPatch):
    capture = _FakeCapture(flags=lambda frame_nb: BufferFlag.ERROR if frame_nb < 3 else BufferFlag(0))
    driver = _driver(monkeypatch, capture, switch_to_high_resolution_for_stills=False, flush_number_frames_after_switch=0)

    driver.set_mode(Mode.STILL)

    assert driver.capture_still(0).to_jpeg() == b"640x480 frame 3"


def test_still_without_valid_frame_fails(monkeypatch: pytest.MonkeyPatch):
    driver = _driver(monkeypatch, _FakeCapture(flags=lambda frame_nb: BufferFlag.ERROR))
    driver.STILL_READ_TIMEOUT = 0.05
    driver.set_mode(Mode.STILL)

    with pytest.raises(TimeoutError):
        driver.capture_still(0)


def test_flushing_many_frames_is_no_timeout(monkeypatch: pytest.MonkeyPatch):
    """a slow camera needs longer to deliver all of them than a valid frame may take"""
    driver = _driver(monkeypatch, _FakeCapture(), flush_number_frames_after_switch=20)
    driver.STILL_READ_TIMEOUT = 0.05  # a frame every 5 ms
    driver.set_mode(Mode.STILL)

    assert driver.capture_still(0).to_jpeg().endswith(b"frame 21")


def test_camera_not_counting_its_frames_times_out(monkeypatch: pytest.MonkeyPatch):
    driver = _driver(monkeypatch, _FakeCapture())
    driver.STILL_READ_TIMEOUT = 0.05
    monkeypatch.setattr(driver, "_next_frame", lambda timeout: _FakeFrame(frame_nb=0, flags=BufferFlag(0)))
    driver.set_mode(Mode.STILL)

    with pytest.raises(TimeoutError):
        driver.capture_still(0)


def test_standby_stops_the_stream(monkeypatch: pytest.MonkeyPatch):
    capture = _FakeCapture()
    driver = _driver(monkeypatch, capture)
    driver.set_mode(Mode.PREVIEW)
    driver.read_preview(1.0)
    assert capture.streaming

    driver.set_mode(Mode.STANDBY)

    assert not capture.streaming


def test_photo_after_reconnecting_the_camera_in_standby(monkeypatch: pytest.MonkeyPatch):
    """a camera unplugged for a moment is a new device, the old connection does not work anymore"""
    old, new = _FakeCapture(), _FakeCapture()
    driver = _driver(monkeypatch, old, flush_number_frames_after_switch=0)
    old_device = driver._device
    assert isinstance(old_device, MagicMock)
    monkeypatch.setattr(driver, "_get_device", lambda device_text: MagicMock())
    monkeypatch.setattr(webcamv4l, "VideoCapture", lambda device: new)
    monkeypatch.setattr(new, "set_fps", lambda fps: None, raising=False)

    def set_format(width, height):
        assert driver._capture is new, "No such device"
        new.set_format(width, height, "MJPG")
        driver._fmt_pixel_format = PixelFormat.MJPEG

    driver.set_mode(Mode.STANDBY)
    old_device.close.assert_called_once()
    monkeypatch.setattr(driver, "_set_format", set_format)

    driver.set_mode(Mode.STILL)

    assert driver.capture_still(0).to_jpeg()


def test_no_frame_in_time(monkeypatch: pytest.MonkeyPatch):
    driver = _driver(monkeypatch, _FakeCapture())
    monkeypatch.setattr(driver, "_wait_readable", lambda timeout: False)
    driver.set_mode(Mode.PREVIEW)

    assert driver.read_preview(0.01) is None


def test_unsupported_pixel_format_is_a_config_error():
    driver = WebcamV4lDriver(GroupCameraV4l2())
    driver._capture = MagicMock()
    driver._capture.get_format.return_value = SimpleNamespace(width=640, height=480, pixel_format=PixelFormat.H264)

    with pytest.raises(CameraConfigError):
        driver.set_mode(Mode.PREVIEW)


def test_busy_camera_is_no_config_error():
    """another program is using the camera, so its format is reported and cannot be changed"""
    driver = WebcamV4lDriver(GroupCameraV4l2())
    driver._capture = MagicMock()
    driver._capture.set_format.side_effect = OSError(errno.EBUSY, "Device or resource busy")
    driver._capture.get_format.return_value = SimpleNamespace(width=640, height=480, pixel_format=PixelFormat.NV12)

    with pytest.raises(RuntimeError) as exc_info:
        driver.set_mode(Mode.PREVIEW)

    assert not isinstance(exc_info.value, CameraConfigError)


@pytest.mark.parametrize(("pixel_format", "bytes_per_pixel"), [(PixelFormat.YUYV, 2), (PixelFormat.YUV420, 1.5)])
def test_raw_frames_are_converted(pixel_format: PixelFormat, bytes_per_pixel: float):
    data = numpy.full(int(64 * 48 * bytes_per_pixel), 128, dtype=numpy.uint8).tobytes()

    picture = V4l2RawPicture(data, 64, 48, pixel_format)
    video = prepare_video_frame(picture.to_video_frame(), 1)
    assert (video.width, video.height, video.format.name) == (64, 48, "yuv420p")
    jpeg = picture.to_jpeg()

    with Image.open(io.BytesIO(jpeg)) as img:
        assert img.size == (64, 48)


@pytest.mark.parametrize(
    ("full_range", "y", "u", "v", "expected"),
    [
        (False, 235, 128, 128, (255, 255, 255)),
        (False, 16, 128, 128, (0, 0, 0)),
        (False, 81, 90, 240, (255, 0, 0)),
        (True, 255, 128, 128, (255, 255, 255)),
        (True, 0, 128, 128, (0, 0, 0)),
        (True, 76, 85, 255, (255, 0, 0)),
    ],
)
def test_yuv420_uses_the_full_range_of_the_jpeg(full_range: bool, y: int, u: int, v: int, expected: tuple[int, int, int]):
    data = bytes([y]) * (64 * 48) + bytes([u]) * (32 * 24) + bytes([v]) * (32 * 24)

    picture = V4l2RawPicture(data, 64, 48, PixelFormat.YUV420, full_range)
    video = prepare_video_frame(picture.to_video_frame(), 1)
    assert tuple(video.to_ndarray(format="rgb24")[24, 32].tolist()) == pytest.approx(expected, abs=5)
    jpeg = picture.to_jpeg()

    with Image.open(io.BytesIO(jpeg)) as img:
        assert img.getpixel((32, 24)) == pytest.approx(expected, abs=3)


@pytest.mark.parametrize(
    ("quantization", "colorspace", "full_range"),
    [
        (Quantization.DEFAULT, Colorspace.SRGB, False),
        (Quantization.DEFAULT, Colorspace.JPEG, True),
        (Quantization.LIM_RANGE, Colorspace.JPEG, False),
        (Quantization.FULL_RANGE, Colorspace.SRGB, True),
    ],
)
def test_range_is_taken_from_the_camera(monkeypatch: pytest.MonkeyPatch, quantization: Quantization, colorspace: Colorspace, full_range: bool):
    pix = SimpleNamespace(quantization=quantization, colorspace=colorspace)
    monkeypatch.setattr(webcamv4l, "get_raw_format", lambda *args: SimpleNamespace(fmt=SimpleNamespace(pix=pix)))
    driver = WebcamV4lDriver(GroupCameraV4l2(pixel_format_fourcc="YU12"))
    driver._capture = MagicMock()
    driver._capture.get_format.return_value = SimpleNamespace(width=640, height=480, pixel_format=PixelFormat.YUV420)
    driver.set_mode(Mode.PREVIEW)

    picture = driver._picture(_FakeFrame(data=b"", width=640, height=480, timestamp=0.0))  # ty: ignore[invalid-argument-type]

    assert isinstance(picture, V4l2RawPicture)
    assert picture.full_range is full_range


def _connect(monkeypatch: pytest.MonkeyPatch, links: dict[str, dict[str, str]], devices: dict[str, SimpleNamespace | OSError]):
    """fake the device files and the persistent names of the system"""

    def open_device(file: Path):
        info = devices[str(file)]
        if isinstance(info, OSError):
            raise info
        device = MagicMock()
        device.__enter__.return_value.info = info
        return device

    monkeypatch.setattr(webcamv4l, "iter_video_files", lambda: [Path(file) for file in devices])
    monkeypatch.setattr(webcamv4l, "Device", open_device)
    monkeypatch.setattr(webcamv4l, "_device_links", lambda folder: {Path(file): link for file, link in links.get(folder, {}).items()})


def _info(card: str, bus_info: str = "usb-1", capability: Capability = Capability.VIDEO_CAPTURE) -> SimpleNamespace:
    return SimpleNamespace(card=card, bus_info=bus_info, device_capabilities=capability | Capability.STREAMING)


def test_discover_lists_only_devices_delivering_pictures(monkeypatch: pytest.MonkeyPatch):
    _connect(
        monkeypatch,
        {"/dev/v4l/by-id": {"/dev/video0": "/dev/v4l/by-id/webcam-index0", "/dev/video1": "/dev/v4l/by-id/webcam-index1"}},
        {
            "/dev/video10": _info("Virtual", "platform:v4l2loopback-000"),
            "/dev/video0": _info("Webcam "),
            "/dev/video1": _info("Webcam", capability=Capability.META_CAPTURE),
            "/dev/video2": _info("unicam", "platform:fe801000.csi"),
            "/dev/video3": OSError("gone meanwhile"),
        },
    )

    assert WebcamV4lDriver.discover() == [
        DiscoveredCamera(value="/dev/v4l/by-id/webcam-index0", label="Webcam (/dev/video0)"),
        DiscoveredCamera(value="/dev/video10", label="Virtual (/dev/video10)"),
    ]


def test_discover_tells_identical_cameras_apart(monkeypatch: pytest.MonkeyPatch):
    """both have the same id, so it belongs to only one of them"""
    _connect(
        monkeypatch,
        {
            "/dev/v4l/by-id": {"/dev/video2": "/dev/v4l/by-id/webcam", "/dev/video4": "/dev/v4l/by-id/other"},
            "/dev/v4l/by-path": {"/dev/video0": "/dev/v4l/by-path/port1", "/dev/video2": "/dev/v4l/by-path/port2"},
        },
        {"/dev/video0": _info("Webcam"), "/dev/video2": _info("Webcam"), "/dev/video4": _info("Other")},
    )

    assert [camera.value for camera in WebcamV4lDriver.discover()] == [
        "/dev/v4l/by-path/port1",
        "/dev/v4l/by-path/port2",
        "/dev/v4l/by-id/other",
    ]


## tests with a camera


@pytest.fixture(scope="module")
def webcam_v4l() -> Generator[tuple[CameraSession, CameraLoop]]:
    driver = WebcamV4lDriver(
        GroupCameraV4l2(device_identifier=connected_camera(WebcamV4lDriver), HIRES_CAM_RESOLUTION_WIDTH=640, HIRES_CAM_RESOLUTION_HEIGHT=480)
    )

    with running_session(driver) as running:
        yield running


@pytest.mark.parametrize("switch_to_hires", [True, False])
@pytest.mark.parametrize("fourcc", ["MJPG", "YUYV"])
def test_get_images_webcamv4l(webcam_v4l: tuple[CameraSession, CameraLoop], switch_to_hires: bool, fourcc: str):
    session, loop = webcam_v4l
    driver = session.driver
    assert isinstance(driver, WebcamV4lDriver)
    driver._config.switch_to_high_resolution_for_stills = switch_to_hires
    driver._config.pixel_format_fourcc = fourcc  # ty: ignore[invalid-assignment]
    session.reconnect()
    time.sleep(0.05)
    assert wait_until(session.is_running, timeout=10)

    path: Path = loop.run(session.capture_still(None), timeout=20)
    frame = loop.run(session.next_frame(None, None, 5), timeout=20)

    for image in (path, io.BytesIO(frame.data)):
        with Image.open(image) as img:
            img.verify()
    path.unlink()


def test_discover_while_streaming(webcam_v4l: tuple[CameraSession, CameraLoop]):
    session, loop = webcam_v4l
    assert isinstance(session.driver, WebcamV4lDriver)

    assert_discovery_does_not_disturb(session, loop, session.driver._config.device_identifier)
