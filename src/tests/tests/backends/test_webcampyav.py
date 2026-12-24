import errno
import io
import logging
import threading
import weakref
from collections.abc import Generator, Iterator
from contextlib import closing
from types import SimpleNamespace
from typing import Literal, cast
from unittest.mock import MagicMock

import av
import numpy as np
import pytest
from av.container import InputContainer
from av.video.reformatter import ColorRange, VideoReformatter
from PIL import Image

from photobooth.services.backends.webcampyav import WebcamPyavBackend
from photobooth.services.config.groups.cameras import GroupCameraPyav
from photobooth.utils.enumerate import webcameras

from ..util import block_until_device_is_running, get_images

logger = logging.getLogger(name=None)


def test_frame_generator_closes_demuxer():
    class FakePacket:
        pass

    class FakeDemuxer(Iterator[av.Packet]):
        closed = False
        packet_ref: weakref.ReferenceType[FakePacket] | None = None

        def __iter__(self) -> Iterator[av.Packet]:
            return self

        def __next__(self) -> av.Packet:
            packet = FakePacket()
            self.packet_ref = weakref.ref(packet)
            return cast(av.Packet, packet)

        def close(self) -> None:
            self.closed = True

    class FakeInputDevice:
        def __init__(self, demuxer: FakeDemuxer):
            self.demuxer = demuxer

        def demux(self, input_stream: av.VideoStream) -> Iterator[av.Packet]:
            return self.demuxer

    demuxer = FakeDemuxer()
    backend = WebcamPyavBackend(GroupCameraPyav())
    packets = backend.frame_generator(cast(InputContainer, FakeInputDevice(demuxer)), cast(av.VideoStream, object()))

    with closing(packets):
        next(packets)

    assert demuxer.closed
    assert demuxer.packet_ref is not None
    assert demuxer.packet_ref() is None


CAMERA_ERRORS = [
    av.error.InvalidDataError(1094995529, "Invalid data found when processing input"),  # damaged mjpeg frame
    av.error.OSError(errno.ENODEV, "No such device"),  # camera unplugged
    av.error.ArgumentError(errno.EINVAL, "Invalid argument"),
]


@pytest.mark.parametrize("error", CAMERA_ERRORS)
def test_read_error_is_recoverable(error: Exception):
    def demux(input_stream):
        raise error
        yield

    backend = WebcamPyavBackend(GroupCameraPyav())
    packets = backend.frame_generator(cast(InputContainer, SimpleNamespace(demux=demux)), cast(av.VideoStream, object()))

    # a RuntimeError restarts the backend, a PermanentFault would stop it for good
    with pytest.raises(RuntimeError), closing(packets):
        next(packets)


@pytest.mark.parametrize("error", CAMERA_ERRORS)
def test_decode_error_is_recoverable(error: Exception):
    backend = WebcamPyavBackend(GroupCameraPyav())
    packet = MagicMock()
    packet.decode.side_effect = error

    with pytest.raises(RuntimeError):
        backend.decode_frame(packet)


def test_rejected_frame_reopens_camera(monkeypatch: pytest.MonkeyPatch):
    backend = WebcamPyavBackend(GroupCameraPyav(camera_standby_when_inactive=False))
    backend._retry_delay = 0.01
    backend._mode_machine.request_video()

    fake_stream = SimpleNamespace(
        codec_context=SimpleNamespace(
            thread_type=None,
            thread_count=None,
            codec=SimpleNamespace(name="mjpeg"),
            color_range=ColorRange.JPEG,
            width=320,
            height=240,
            flush_buffers=MagicMock(),
        )
    )

    class _RejectedPacket:
        def decode(self):
            raise CAMERA_ERRORS[0]

    class _FakeDevice:
        streams = SimpleNamespace(video=[fake_stream])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def demux(self, input_stream):
            while True:
                yield _RejectedPacket()

    opened: list[bool] = []
    reopened = threading.Event()

    def fake_open(*args, **kwargs):
        opened.append(True)
        if len(opened) > 1:
            reopened.set()
        return _FakeDevice()

    monkeypatch.setattr(av, "open", fake_open)

    backend.start()
    try:
        assert reopened.wait(timeout=5), "camera was not opened again after a rejected frame"
    finally:
        backend.stop()


@pytest.fixture(scope="module")
def backend_pyav() -> Generator[WebcamPyavBackend, None, None]:
    # setup
    backend = WebcamPyavBackend(GroupCameraPyav())

    logger.info("probing for available cameras")
    avail_cams = webcameras()
    if not avail_cams:
        pytest.skip("no camera found, skipping test")

    cameraIndex = avail_cams[0]

    logger.info(f"available camera indexes: {avail_cams}")
    logger.info(f"using first camera index to test: {cameraIndex}")

    backend._config.device_identifier = cameraIndex
    # select a low resolution that all cameras are capable of
    backend._config.cam_resolution_width = 640
    backend._config.cam_resolution_height = 480
    # backend._config.cam_framerate = 30

    # deliver
    backend.start()
    block_until_device_is_running(backend)
    yield backend
    backend.stop()


def test_optimize_mode(backend_pyav: WebcamPyavBackend):
    backend_pyav._handle_switchmode_still_mode()
    backend_pyav._handle_switchmode_video_mode()
    backend_pyav._handle_switchmode_standby()


def test_get_images_webcampyav(backend_pyav: WebcamPyavBackend):
    """get lores and hires images from backend and assert"""
    get_images(backend_pyav)


@pytest.mark.parametrize(("reduce_factor", "frame_size", "expected_size"), [(1, (320, 240), (320, 240)), (2, (642, 482), (320, 240))])
def test_encode_lores_frame_uses_actual_even_dimensions(
    reduce_factor: Literal[1, 2, 4, 8], frame_size: tuple[int, int], expected_size: tuple[int, int]
):
    # Configured resolution intentionally differs from actual negotiated frame_size
    cfg = GroupCameraPyav(
        cam_resolution_width=1920,
        cam_resolution_height=1080,
        preview_resolution_reduce_factor=reduce_factor,
    )
    backend = WebcamPyavBackend(cfg)
    rgb = np.full((frame_size[1], frame_size[0], 3), 120, dtype=np.uint8)
    frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")

    jpeg_bytes = backend._encode_lores_frame(VideoReformatter(), frame, ColorRange.JPEG)
    with Image.open(io.BytesIO(jpeg_bytes)) as img:
        assert img.size == expected_size


def test_run_service_honors_frame_skip_count(monkeypatch: pytest.MonkeyPatch):
    cfg = GroupCameraPyav(frame_skip_count=3, camera_standby_when_inactive=False)
    backend = WebcamPyavBackend(cfg)
    backend._mode_machine.request_video()

    fake_stream = SimpleNamespace(
        codec_context=SimpleNamespace(
            thread_type=None,
            thread_count=None,
            codec=SimpleNamespace(name="mjpeg"),
            color_range=ColorRange.JPEG,
            width=320,
            height=240,
            flush_buffers=MagicMock(),
        )
    )

    class _FakeDevice:
        streams = SimpleNamespace(video=[fake_stream])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    packets = [object() for _ in range(7)]

    def fake_generator(input_device, input_stream):
        yield from packets
        backend._stop_event.set()

    emitted: list[bytes] = []

    monkeypatch.setattr(av, "open", lambda *args, **kwargs: _FakeDevice())
    monkeypatch.setattr(backend, "frame_generator", fake_generator)
    monkeypatch.setattr(backend, "decode_frame", lambda pkt: pkt)
    monkeypatch.setattr(backend, "_encode_lores_frame", lambda reformatter, frame, cr: emitted.append(b"jpg") or b"jpg")

    backend.run_service()

    # 7 packets with skip_count=3 -> emitted on indices 0, 3, 6 => 3 frames
    assert len(emitted) == 3
