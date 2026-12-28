import logging
import sys
import time
from collections import deque
from collections.abc import Generator
from dataclasses import replace
from functools import cache
from typing import cast

import av
import av.error
from av.codec import Capabilities, Codec
from av.codec.codec import UnknownCodecError
from av.container import InputContainer
from av.video.reformatter import ColorRange

from ...utils.exceptions import CameraConfigError
from ..camera.driver import CameraDriver, DiscoveredCamera, JpegPicture, Mode, Picture, device_timestamp
from ..camera.modes import CameraModes
from ..config.groups.cameras import GroupCameraPyav
from .utils.webcam_devices import connected_cameras
from .utils.webcam_pictures import PyavPreviewPicture, PyavRawStillPicture, StreamFormat

logger = logging.getLogger(__name__)

input_ffmpeg_device = None
# determine the input device based on platform
if sys.platform == "win32":
    # https://ffmpeg.org/ffmpeg-devices.html#dshow  https://trac.ffmpeg.org/wiki/DirectShow
    input_ffmpeg_device = "dshow"
elif sys.platform == "darwin":
    # https://ffmpeg.org/ffmpeg-devices.html#avfoundation
    input_ffmpeg_device = "avfoundation"
elif sys.platform == "linux":
    # https://ffmpeg.org/ffmpeg-devices.html#video4linux2_002c-v4l2
    input_ffmpeg_device = "v4l2"


class WebcamPyavDriver(CameraDriver):
    file_prefix = "pyav"
    can_preview_in_still_mode = True
    STILL_READ_TIMEOUT = 5.0  # seconds to get a frame taken after the trigger

    def __init__(self, config: GroupCameraPyav):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
            resting_mode=config.default_mode,
        )
        self._config: GroupCameraPyav = config
        self._modes = CameraModes.from_config(config)
        self._mode = Mode.PREVIEW
        self._size = self._modes.photo  # asked for while streaming

        self._input: InputContainer | None = None  # set while streaming
        self._stream: av.VideoStream | None = None
        self._demuxer: Generator[av.Packet] | None = None
        self._format: StreamFormat | None = None
        # time.monotonic() minus the device time of the last few seconds of pictures, used on Windows
        self._clock_offsets: deque[float] = deque(maxlen=150)

        # for debugging purposes output some information about underlying libs
        self._version_codec_info()

    def __str__(self):
        return f"{self.__class__.__name__}:{self._config.device_identifier}"

    @classmethod
    def discover(cls) -> list[DiscoveredCamera]:
        return [DiscoveredCamera(value=value, label=f"{name} ({location})" if location else name) for value, name, location in connected_cameras()]

    def _device_name_platform(self) -> str:
        device = self._config.device_identifier

        if sys.platform == "win32":
            return f"video={device}"
        if sys.platform == "linux" and device.isdecimal():
            return f"/dev/video{device}"

        return device

    def open(self):
        # the device is opened only while streaming, so standby releases it.
        if input_ffmpeg_device is None:
            raise CameraConfigError("the platform is not supported")

    def close(self):
        self._close_stream()

    def set_mode(self, mode: Mode):
        if mode is Mode.STANDBY:
            self._close_stream()
        else:
            self._mode = mode
            size = self._modes.photo if mode is Mode.STILL else self._modes.video
            if size != self._size:
                self._close_stream()
                self._size = size
            self._open_stream()

    def read_preview(self, timeout: float) -> Picture | None:
        packet = self._next_packet()

        assert self._format
        # While counting down for a photo, the larger stream is treated like one that fits into the video resolution.
        fit_into = self._modes.video if self._size != self._modes.video else None
        return PyavPreviewPicture(bytes(packet), self._format, self._modes.factor, self._timestamp(packet), fit_into=fit_into)

    def capture_still(self, view: int) -> Picture:
        # the running stream, but not a picture from before the trigger that waited in the buffer
        triggered = time.monotonic()
        while True:
            packet = self._next_packet()
            timestamp = self._timestamp(packet)
            if timestamp >= triggered:
                break
            if time.monotonic() - triggered > self.STILL_READ_TIMEOUT:
                raise TimeoutError(f"{self} delivered no new frame within {self.STILL_READ_TIMEOUT}s")

        assert self._format
        if self._format.codec_name == "mjpeg":
            # the packet is the jpeg already
            return JpegPicture(bytes(packet), timestamp=timestamp)

        return PyavRawStillPicture(bytes(packet), self._format, timestamp)

    def _timestamp(self, packet: av.Packet) -> float:
        if packet.pts is None or packet.time_base is None:
            return time.monotonic()

        seconds = float(packet.pts * packet.time_base)
        if sys.platform == "win32":
            # DirectShow counts from a zero of its own, which may be anywhere near that of time.monotonic().
            # A picture that did not wait in the buffer tells the offset between the two best.
            self._clock_offsets.append(time.monotonic() - seconds)
            seconds += min(self._clock_offsets)

        return device_timestamp(seconds)

    def _options(self) -> dict[str, str]:
        options = {
            "video_size": f"{self._size[0]}x{self._size[1]}",
        }

        if sys.platform == "darwin":
            if self._config.pixel_format != "auto":  # if auto, set nothing let's avfoundation choose
                options["pixel_format"] = self._config.pixel_format
            options["probesize"] = "10000000"
            options["analyzeduration"] = "2000000"
        elif sys.platform == "win32":
            # dshow can be asked for uncompressed formats only. Otherwise it takes the first format of the camera
            # that has the resolution and framerate asked for, which may be MJPEG.
            if self._config.pixel_format not in ("auto", "mjpeg"):
                options["pixel_format"] = self._config.pixel_format
            # the default of 3 MB is smaller than one 1080p yuyv422 picture, so every short stall logs "frame dropped"
            options["rtbufsize"] = "16M"
        else:
            if self._config.pixel_format == "auto":
                options["input_format"] = "mjpeg"
            else:
                options["input_format"] = self._config.pixel_format

        # avfoundation has ntsc as default, webcams refuse to work with that. dshow and avfoundation fail to open with a
        # framerate the camera does not offer, v4l2 takes the closest one.
        photo, video = self._config.framerate_still_mode, self._config.framerate_video_mode
        if self._modes.photo == self._modes.video:
            # One uninterrupted stream must serve both modes. Zero asks for the device default.
            framerate = max(photo, video) if photo and video else 0
        else:
            framerate = photo if self._mode is Mode.STILL else video
        if framerate:
            options["framerate"] = str(framerate)

        return options

    def _open_stream(self):
        if self._input:
            return

        try:
            logger.info(f"trying to open camera '{self._config.device_identifier}'")
            self._input = av.open(self._device_name_platform(), format=input_ffmpeg_device, options=self._options())
        except FileNotFoundError:
            logger.error(f"camera '{self._config.device_identifier}' not found, is it plugged in? Otherwise check the camera name in the settings.")
            raise
        except Exception as exc:
            logger.critical(
                f"cannot open camera, error {exc}. Likely the camera is not plugged in, the camera name is wrong "
                "or the parameter set is not supported by the camera."
            )
            raise

        input_stream = self._stream = self._input.streams.video[0]
        context = input_stream.codec_context
        codec_name = context.codec.name
        if codec_name not in ("mjpeg", "rawvideo"):
            raise CameraConfigError(f"The webcam's codec {codec_name} is not supported!")

        self._format = StreamFormat(
            codec_name=codec_name,
            width=context.width or self._size[0],
            height=context.height or self._size[1],
            pix_fmt=context.pix_fmt,
            color_range=context.color_range,
        )
        if codec_name == "rawvideo":
            self._format = replace(self._format, codec_tag=context.codec_tag, extradata=context.extradata)
            if sys.platform == "win32" and self._config.pixel_format == "mjpeg":
                logger.warning(
                    f"the camera delivers {context.pix_fmt} instead of MJPEG, on Windows it cannot be requested. "
                    "Setting a frame rate that only the MJPEG mode of the camera offers may help."
                )
        preview_w, preview_h = self._modes.preview

        logger.info(f"input_device: {self._input}")
        logger.info(f"input_stream: {input_stream} (configured pixel_format: {self._config.pixel_format})")
        logger.info(f"color_range: {ColorRange(self._format.color_range).name} (Range JPEG=full, MPEG=limited)")
        logger.info(f"livestream resolution: {preview_w}x{preview_h}")

        self._clock_offsets.clear()  # a new stream may count from another zero
        self._demuxer = self._demux()
        self._next_packet()  # some cameras send garbage right after opening (here Insta360 Link 2C Pro)

    def _close_stream(self):
        demuxer, self._demuxer = self._demuxer, None
        input_device, self._input = self._input, None
        self._stream = None

        if demuxer:
            demuxer.close()
        if input_device:
            input_device.close()

    def _demux(self) -> Generator[av.Packet]:
        assert self._input and self._stream
        return cast(Generator[av.Packet], self._input.demux(self._stream))

    def _next_packet(self) -> av.Packet:
        for _ in range(200):
            assert self._demuxer
            try:
                packet = next(self._demuxer)
                if packet.size:
                    return packet
                continue  # v4l2 delivers empty ones when the camera is unplugged, they are no picture
            except StopIteration as exc:  # EOFError in FFmpeg is raised by demux() as StopIteration
                # macOS seems it exhausts the iterator mid-stream, elsewhere the camera is gone.
                if sys.platform != "darwin":
                    raise RuntimeError("the camera stream ended") from exc
            except av.error.BlockingIOError:
                pass  # Catching specific PyAV exception mapping to EAGAIN on Mac

            # recreate the iterator without reopening the device
            time.sleep(0.01)
            self._demuxer = self._demux()

        raise RuntimeError("Stream stalled. Too many consecutive errors reading from the camera.")

    @staticmethod
    @cache
    def _version_codec_info():
        logger.info(f"PyAv location {av.__file__}, package version {av.__version__}")
        logger.info(f"PyAv uses ffmpeg version {av.ffmpeg_version_info}")
        logger.info(f"PyAv library versions: {av.library_versions}")

        if not logger.isEnabledFor(logging.DEBUG):
            return
        for codec in av.codecs_available:
            try:
                o_codec = Codec(codec, "w")  # choose codec for writing otherwise it's decoders
            except UnknownCodecError:
                pass
            else:
                if "264" in o_codec.name:
                    capabs = []
                    for cap in Capabilities:
                        if o_codec.capabilities & cap.value:
                            capabs.append(cap.name)

                    logger.debug(f"- {o_codec.name} | {o_codec.long_name} | Hardware: {'hardware' in capabs} | Capabilities: {capabs}")
