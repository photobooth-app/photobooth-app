import logging
import select
import time
from collections.abc import Generator
from pathlib import Path
from typing import cast

import av
import cv2
import numpy
import simplejpeg
from av.video.reformatter import ColorRange
from linuxpy.video.device import BufferFlag, BufferType, Capability, Device, Frame, PixelFormat, VideoCapture, get_raw_format, iter_video_files
from linuxpy.video.raw import Colorspace, Quantization, v4l2_fourcc

from ...utils.exceptions import CameraConfigError
from ..camera.driver import CameraDriver, DiscoveredCamera, JpegPicture, Mode, Picture, device_timestamp
from ..camera.framerate import FrameRateLimiter
from ..config.groups.cameras import GroupCameraV4l2

logger = logging.getLogger(__name__)


# YUV in limited range (Y 16-235, U and V 16-240) to the full range of a JPEG
_LUMA_TO_FULL = ((numpy.arange(256) - 16) * 255 / 219).round().clip(0, 255).astype(numpy.uint8)
_CHROMA_TO_FULL = ((numpy.arange(256) - 128) * 255 / 224 + 128).round().clip(0, 255).astype(numpy.uint8)


class V4l2RawPicture(Picture):
    """an uncompressed frame, converted to JPEG later"""

    def __init__(self, data: bytes, width: int, height: int, pixel_format: PixelFormat, full_range: bool = False, timestamp: float | None = None):
        super().__init__(timestamp=timestamp)
        self.data = data
        self.width = width
        self.height = height
        self.pixel_format = pixel_format
        self.full_range = full_range

    def to_video_frame(self) -> av.VideoFrame:
        data = numpy.frombuffer(self.data, dtype=numpy.uint8)
        if self.pixel_format == PixelFormat.YUV420:
            frame = av.VideoFrame.from_numpy_buffer(data.reshape(self.height * 3 // 2, self.width), format="yuv420p")
        else:
            frame = av.VideoFrame.from_ndarray(data.reshape(self.height, self.width, 2), format="yuyv422")
        frame.color_range = ColorRange.JPEG if self.full_range else ColorRange.MPEG
        return frame

    def to_jpeg(self) -> bytes:
        # https://github.com/tiagocoutinho/linuxpy/blob/d223fa2b9078fd5b0ba1415ddea5c38f938398c5/examples/video/web/common.py#L29
        h, w = self.height, self.width
        arr = numpy.frombuffer(self.data, dtype="u1")

        if self.pixel_format == PixelFormat.YUV420:  # v4l raw int enum 12  YUV 4:2:0
            Y = arr[0 : h * w].reshape((h, w))
            U = arr[h * w : h * w + (h // 2) * (w // 2)].reshape((h // 2, w // 2))
            V = arr[h * w + (h // 2) * (w // 2) :].reshape((h // 2, w // 2))

            if not self.full_range:
                Y, U, V = cv2.LUT(Y, _LUMA_TO_FULL), cv2.LUT(U, _CHROMA_TO_FULL), cv2.LUT(V, _CHROMA_TO_FULL)

            return simplejpeg.encode_jpeg_yuv_planes(Y=Y, U=U, V=V, quality=90, fastdct=True)

        # YUYV, v4l raw int enum 16  YUV 4:2:2
        # simplejpeg.encode_jpeg_yuv_planes would be most efficient but needs planar data,
        # but webcam YUVY is non-planar and also full range (not limited quantisation).
        # It was tested to convert YUYV data using numpy and feed to yuv_encode directly with not performance benefit.
        # cv2 to convert to planar YUV would be most efficient but is not avail :(
        bgr = cv2.cvtColor(arr.reshape(h, w, -1), cv2.COLOR_YUV2RGB_YUYV)

        return simplejpeg.encode_jpeg(bgr, quality=90, fastdct=True)


def _capture_devices() -> dict[Path, str]:
    """device files that deliver pictures and the names of their cameras"""
    devices: dict[Path, str] = {}

    for file in sorted(iter_video_files(), key=lambda file: (len(file.name), file.name)):
        try:
            with Device(file) as device:
                info = device.info
                assert info
                # the Pi has devices for its own camera and codecs, virtual cameras are the only ones of interest here
                internal = info.bus_info.startswith("platform:") and "loopback" not in info.bus_info
                # a webcam has a device for metadata too
                if Capability.VIDEO_CAPTURE in info.device_capabilities and not internal:
                    devices[file] = info.card.strip()
        except OSError as exc:
            logger.debug(f"skipping {file}: {exc}")

    return devices


def _device_links(folder: str) -> dict[Path, str]:
    """persistent names of the device files"""
    links: dict[Path, str] = {}
    for link in sorted(Path(folder).glob("*")):
        links.setdefault(link.resolve(), str(link))

    return links


class WebcamV4lDriver(CameraDriver):
    file_prefix = "v4l2"
    STILL_READ_TIMEOUT = 5.0  # seconds to get a valid frame for a photo, starting after the flushed ones

    def __init__(self, config: GroupCameraV4l2):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraV4l2 = config
        self.can_preview_in_still_mode = not config.switch_to_high_resolution_for_stills or (
            config.CAM_RESOLUTION_WIDTH == config.HIRES_CAM_RESOLUTION_WIDTH and config.CAM_RESOLUTION_HEIGHT == config.HIRES_CAM_RESOLUTION_HEIGHT
        )

        self._device: Device | None = None
        self._capture: VideoCapture | None = None
        self._frames: Generator[Frame] | None = None  # set while streaming
        self._fmt_pixel_format: PixelFormat | None = None
        self._fmt_full_range = False
        self._skip_frames_after_switch: int = 0
        self._limiter = FrameRateLimiter(config.framerate)

    def __str__(self):
        return f"{self.__class__.__name__}:{self._config.device_identifier}"

    @classmethod
    def discover(cls) -> list[DiscoveredCamera]:
        devices = _capture_devices()
        by_id, by_path = _device_links("/dev/v4l/by-id"), _device_links("/dev/v4l/by-path")

        # Identical cameras without a serial number share one id, after a restart it may belong to the other one.
        # The USB port they are connected to tells them apart.
        ambiguous = {name for file, name in devices.items() if file not in by_id}

        return [
            DiscoveredCamera(
                value=(by_path if name in ambiguous else by_id).get(file, str(file)),
                label=f"{name} ({file})",
            )
            for file, name in devices.items()
        ]

    def open(self):
        self._device = self._get_device(self._config.device_identifier)
        self._device.open()
        self._capture = VideoCapture(self._device)

        logger.info(f"webcam device index: {self._config.device_identifier}")
        logger.info(f"webcam name: {self._device.info.card if self._device.info else 'unknown'}")

        try:
            self._capture.set_fps(25)
        except OSError as exc:
            logger.warning(f"cannot set_fps due to error: {exc}")
            # continue even if error occured, camera might not support fps setting...

    def close(self):
        try:
            self._stop_stream()
        except Exception as exc:
            logger.warning(f"error stopping the stream of {self}: {exc}")

        if self._device:
            self._device.close()
            self._device = None
        self._capture = None

    def set_mode(self, mode: Mode):
        if mode is Mode.STANDBY:
            # A camera unplugged and connected again meanwhile would not work with the old connection.
            self.close()
            return

        if self._capture is None:
            self.open()

        hires = mode is Mode.STILL and self._config.switch_to_high_resolution_for_stills
        self._skip_frames_after_switch = 1 + self._config.flush_number_frames_after_switch if hires else 1

        # Keep the live view running across the countdown. capture_still starts a fresh stream at the trigger.
        if self.can_preview_in_still_mode and self._frames is not None:
            return

        # the format can only be changed while not streaming
        self._stop_stream()
        if hires:
            self._set_format(self._config.HIRES_CAM_RESOLUTION_WIDTH, self._config.HIRES_CAM_RESOLUTION_HEIGHT)
        else:
            self._set_format(self._config.CAM_RESOLUTION_WIDTH, self._config.CAM_RESOLUTION_HEIGHT)

    def read_preview(self, timeout: float) -> Picture | None:
        frame = self._next_frame(timeout)

        if frame is None or self._is_flushed(frame):
            return None

        if frame.flags & BufferFlag.ERROR:
            logger.debug("skipping invalid preview frame (ERROR flag set)")
            return None

        if not self._limiter.should_process_frame():
            return None

        return self._picture(frame)

    def capture_still(self, view: int) -> Picture:
        # a new stream, so there is no frame from before the capture
        self._stop_stream()
        deadline = time.monotonic() + self.STILL_READ_TIMEOUT
        last_flushed = -1

        try:
            while time.monotonic() < deadline:
                frame = self._next_frame(1.0)

                if frame is None:
                    continue

                if self._is_flushed(frame):
                    # the camera delivers, and many frames to flush take a while if it is slow
                    if frame.frame_nb > last_flushed:
                        last_flushed = frame.frame_nb
                        deadline = time.monotonic() + self.STILL_READ_TIMEOUT
                    continue

                if frame.flags & BufferFlag.ERROR:
                    # This frame is corrupted / incomplete / non-JPEG
                    logger.warning("skipping invalid still frame (ERROR flag set)")
                    continue

                logger.info(f"flushed {frame.frame_nb} frames before capture image")

                return self._picture(frame)
        finally:
            self._stop_stream()

        raise TimeoutError(f"{self} delivered no valid frame within {self.STILL_READ_TIMEOUT}s")

    def _is_flushed(self, frame: Frame) -> bool:
        # always flush the very first frame. some cameras might send garbage (here Insta360 Link 2C Pro)
        return frame.frame_nb == 0 or frame.frame_nb < self._skip_frames_after_switch

    def _picture(self, frame: Frame) -> Picture:
        assert self._fmt_pixel_format is not None

        # the data is a copy already, the buffer is back at the camera
        data = bytes(frame)
        timestamp = device_timestamp(frame.timestamp)

        if self._fmt_pixel_format in (PixelFormat.MJPEG, PixelFormat.JPEG):
            return JpegPicture(data, timestamp=timestamp)

        return V4l2RawPicture(data, frame.width, frame.height, self._fmt_pixel_format, self._fmt_full_range, timestamp)

    def _next_frame(self, timeout: float) -> Frame | None:
        """None if the camera did not deliver a frame in time"""
        if self._frames is None:
            assert self._capture
            self._capture.open()  # starts streaming
            self._limiter.reset()
            self._frames = cast(Generator[Frame], iter(self._capture))

        # wait here with timeout, the generator would wait forever
        if not self._wait_readable(timeout):
            return None

        assert self._frames is not None
        return next(self._frames)

    def _wait_readable(self, timeout: float) -> bool:
        assert self._device
        return bool(select.select((self._device,), (), (), timeout)[0])

    def _stop_stream(self):
        if self._frames is None:
            return

        frames, self._frames = self._frames, None
        frames.close()
        assert self._capture
        try:
            self._capture.close()
        except ValueError:
            pass

    def _set_format(self, width: int, height: int):
        assert self._capture

        set_format_error: Exception | None = None
        try:
            # pixel_format is handed over to v4l_fourcc, so it needs to be MJPG for MJPEG
            self._capture.set_format(width, height, self._config.pixel_format_fourcc)
        except Exception as exc:
            logger.error(f"error switching mode due to {exc}")
            set_format_error = exc

        fmt = self._capture.get_format()
        px_fmt_req = PixelFormat(v4l2_fourcc(*self._config.pixel_format_fourcc))
        logger.info(f"requested resolution is {width}x{height}, format {px_fmt_req.name}")
        logger.info(f"   actual resolution is {fmt.width}x{fmt.height}, format {fmt.pixel_format.name}")

        # save for later use
        self._fmt_pixel_format = fmt.pixel_format

        assert self._fmt_pixel_format
        if self._fmt_pixel_format not in (
            PixelFormat.MJPEG,
            PixelFormat.JPEG,
            PixelFormat.YUYV,
            PixelFormat.YUV420,
        ):
            if set_format_error:
                # e.g. another program uses the camera, that might change
                raise RuntimeError(f"cannot set the format of the camera: {set_format_error}") from set_format_error

            raise CameraConfigError(
                f"Camera selected pixel_format '{self._fmt_pixel_format.name}', but it is not supported. Your camera is probably not supported."
            )

        self._fmt_full_range = self._is_full_range()

        if fmt.width != width or fmt.height != height:
            logger.warning(
                f"Actual camera resolution {fmt.width}x{fmt.height} is different from requested resolution {width}x{height}! "
                "You should consider to set a proper resolution for the camera!"
            )
        if v4l2_fourcc(*self._config.pixel_format_fourcc) != self._fmt_pixel_format:
            logger.warning(
                f"Actual camera pixel_format {self._fmt_pixel_format.name} is different from requested format {self._config.pixel_format_fourcc}! "
                "You should consider to select the correct pixel format!"
            )

    def _is_full_range(self) -> bool:
        pix = get_raw_format(self._device, BufferType.VIDEO_CAPTURE).fmt.pix

        if pix.quantization == Quantization.DEFAULT:
            # The camera does not tell its range. It is assumed to be limited then, as the kernel defines it for YUV (except for
            # the JPEG colorspace). If the camera delivers full range nevertheless, the picture has a bit too much contrast.
            return pix.colorspace == Colorspace.JPEG

        return pix.quantization == Quantization.FULL_RANGE

    def _get_device(self, device_text: str | int):
        # translate id or /dev/v4l/xxx to Device
        # https://github.com/tiagocoutinho/linuxpy/blob/d223fa2b9078fd5b0ba1415ddea5c38f938398c5/examples/video/video_capture.py#L47

        try:
            return Device.from_id(int(device_text))
        except ValueError:
            return Device(device_text)
