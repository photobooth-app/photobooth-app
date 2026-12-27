import io
import logging
import re
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Generator
from dataclasses import dataclass, replace
from typing import cast

import av
import av.error
import simplejpeg
from av.codec import Capabilities, Codec
from av.codec.codec import UnknownCodecError
from av.container import InputContainer
from av.video.codeccontext import VideoCodecContext
from av.video.reformatter import ColorRange, Interpolation, VideoReformatter

from ...utils.exceptions import CameraConfigError
from ..camera.driver import CameraDriver, DiscoveredCamera, JpegPicture, Mode, Picture, device_timestamp
from ..camera.video import decode_jpeg, yuv420
from ..config.groups.cameras import GroupCameraPyav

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


@dataclass(frozen=True)
class StreamFormat:
    """what is needed to decode a packet without the stream it was read from"""

    codec_name: str  # mjpeg or rawvideo
    width: int
    height: int
    pix_fmt: str | None
    color_range: int
    # rawvideo only, without them YV12 has swapped colors and RGB from Windows is upside down
    codec_tag: str = "\0\0\0\0"
    extradata: bytes | None = None


# decoders and reformatter must not be shared between threads, each encoder thread has its own
_thread_local = threading.local()


def decode_packet(data: bytes, stream: StreamFormat) -> av.VideoFrame:
    if stream.codec_name == "mjpeg":
        return decode_jpeg(data)

    decoders: dict[StreamFormat, VideoCodecContext] = _thread_local.__dict__.setdefault("decoders", {})

    decoder = decoders.get(stream)
    if decoder is None:
        decoder = decoders[stream] = cast(VideoCodecContext, av.CodecContext.create(stream.codec_name, "r"))
        decoder.thread_count = 1  # no frame delay
        assert stream.pix_fmt
        decoder.width = stream.width
        decoder.height = stream.height
        decoder.pix_fmt = stream.pix_fmt
        decoder.codec_tag = stream.codec_tag
        decoder.extradata = stream.extradata
        decoder.color_range = stream.color_range

    try:
        return decoder.decode(av.Packet(data))[0]
    except Exception as exc:
        del decoders[stream]
        raise RuntimeError(f"Error decoding camera frame! Ensure the settings are correct (device name, fps, resolution, ...) {exc}") from exc


def target_preview_dimensions(width: int, height: int, reduce_factor: int) -> tuple[int, int]:
    # yuv420p requires even width and height
    target_w = max(2, (width // reduce_factor) & ~1)
    target_h = max(2, (height // reduce_factor) & ~1)
    return target_w, target_h


def encode_preview_frame(reformatter: VideoReformatter, frame: av.VideoFrame, src_color_range: int, reduce_factor: int) -> bytes:
    target_w, target_h = target_preview_dimensions(frame.width, frame.height, reduce_factor)

    if (target_w, target_h) != (frame.width, frame.height):
        reformatted = reformatter.reformat(
            frame,
            width=target_w,
            height=target_h,
            interpolation=Interpolation.BILINEAR,
            format="yuv420p",
            src_color_range=src_color_range,
            dst_color_range=ColorRange.JPEG,  # simplejpeg is full range
        )
    else:
        reformatted = reformatter.reformat(
            frame,
            format="yuv420p",
            src_color_range=src_color_range,
            dst_color_range=ColorRange.JPEG,  # simplejpeg is full range
        )

    out_w, out_h = reformatted.width, reformatted.height
    out_frame = reformatted.to_ndarray()

    # compress raw YUV420p to JPEG
    return simplejpeg.encode_jpeg_yuv_planes(
        Y=out_frame[:out_h],
        U=out_frame.reshape(out_h * 3, out_w // 2)[out_h * 2 : out_h * 2 + out_h // 2],
        V=out_frame.reshape(out_h * 3, out_w // 2)[out_h * 2 + out_h // 2 :],
        quality=85,
        fastdct=True,
    )


def _scaled_mjpeg_preview(data: bytes, reduce_factor: int) -> bytes | None:
    """Use JPEG decoder scaling only when it can produce the exact preview size."""
    if reduce_factor not in (2, 4, 8):
        return None

    try:
        # Camera packets can differ from the negotiated stream dimensions.
        height, width, *_ = simplejpeg.decode_jpeg_header(data)
        target_w, target_h = target_preview_dimensions(width, height, reduce_factor)
        if (target_w * reduce_factor, target_h * reduce_factor) != (width, height):
            return None

        rgb = simplejpeg.decode_jpeg(data, colorspace="RGB", min_width=target_w, min_height=target_h)
        if rgb.shape[:2] != (target_h, target_w):
            return None
        return simplejpeg.encode_jpeg(rgb, colorspace="RGB", colorsubsampling="420", quality=85, fastdct=True)
    except (ValueError, RuntimeError):
        # PyAV can handle some camera JPEGs rejected by libjpeg.
        logger.debug("SimpleJPEG preview failed, retrying with PyAV", exc_info=True)
        return None


class PyavPreviewPicture(Picture):
    """Keep the original packet until a consumer requests a conversion."""

    def __init__(self, data: bytes, stream: StreamFormat, reduce_factor: int, timestamp: float | None = None):
        super().__init__(timestamp=timestamp)
        self.data = data
        self.stream = stream
        self.reduce_factor = reduce_factor

    def to_jpeg(self) -> bytes:
        if self.stream.codec_name == "mjpeg":
            if self.reduce_factor == 1:
                return self.data
            # SimpleJPEG assumes full range. Leave explicit video-range conversion to PyAV.
            if self.stream.color_range != ColorRange.MPEG:
                preview = _scaled_mjpeg_preview(self.data, self.reduce_factor)
                if preview is not None:
                    return preview

        reformatter: VideoReformatter = _thread_local.__dict__.setdefault("reformatter", VideoReformatter())

        return encode_preview_frame(reformatter, decode_packet(self.data, self.stream), self.stream.color_range, self.reduce_factor)

    def to_video_frame(self) -> av.VideoFrame:
        frame = decode_packet(self.data, self.stream)
        width, height = target_preview_dimensions(frame.width, frame.height, self.reduce_factor)
        return yuv420(frame, width, height)


class PyavRawStillPicture(Picture):
    """a photo of an uncompressed stream"""

    def __init__(self, data: bytes, stream: StreamFormat, timestamp: float | None = None):
        super().__init__(timestamp=timestamp)
        self.data = data
        self.stream = stream

    def to_jpeg(self) -> bytes:
        image_bytesio = io.BytesIO()
        decode_packet(self.data, self.stream).to_image().save(image_bytesio, format="JPEG", quality=90)

        return image_bytesio.getvalue()


def _camera_names_windows() -> list[str]:
    # Only the names of DirectShow open a camera. Windows may call the same one differently elsewhere, e.g. the built-in
    # cameras of a Surface, and virtual cameras are no devices for Windows at all.
    try:
        devices = av.enumerate_input_devices("dshow")
    except OSError as exc:  # FFmpeg fails if there is no camera, and also if there is no audio input at all
        logger.info(f"DirectShow lists no devices: {exc}")
        return []

    return sorted({device.description for device in devices if "video" in device.media_types})


# The names are asked from the system. PyAV could list the devices as well, but changes the log level of the whole app meanwhile.
def _camera_names_darwin() -> list[str]:
    result = subprocess.run(["system_profiler", "SPCameraDataType"], capture_output=True, text=True)

    # Match lines with exactly 4 spaces, ending with a colon, with no additional colons inside
    names: list[str] = re.findall(r"^\s{4}([^\n:]+):\s*$", result.stdout, re.MULTILINE)
    return [name.strip() for name in names]


class WebcamPyavDriver(CameraDriver):
    file_prefix = "pyav"
    can_preview_in_still_mode = True

    def __init__(self, config: GroupCameraPyav):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraPyav = config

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
        if sys.platform == "linux":
            from .webcamv4l import WebcamV4lDriver

            return WebcamV4lDriver.discover()

        names = _camera_names_windows() if sys.platform == "win32" else _camera_names_darwin()

        return [DiscoveredCamera(value=name, label=name) for name in names]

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
            # photo and preview use the same stream
            self._open_stream()

    def read_preview(self, timeout: float) -> Picture | None:
        packet = self._next_packet()

        assert self._format
        return PyavPreviewPicture(bytes(packet), self._format, self._config.preview_resolution_reduce_factor, self._timestamp(packet))

    def capture_still(self, view: int) -> Picture:
        packet = self._next_packet()

        assert self._format
        if self._format.codec_name == "mjpeg":
            # the packet is the jpeg already
            return JpegPicture(bytes(packet), timestamp=self._timestamp(packet))

        return PyavRawStillPicture(bytes(packet), self._format, self._timestamp(packet))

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
            "video_size": f"{self._config.cam_resolution_width}x{self._config.cam_resolution_height}",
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

        if self._config.cam_framerate > 0:
            # avfoundation has ntsc as default. webcams refuse to work with that framerate, so allow to set it explicit
            # dshow/v4l usually dont need this configured because their default seems reasonable.
            options["framerate"] = str(self._config.cam_framerate)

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
            width=context.width or self._config.cam_resolution_width,
            height=context.height or self._config.cam_resolution_height,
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
        preview_w, preview_h = target_preview_dimensions(self._format.width, self._format.height, self._config.preview_resolution_reduce_factor)

        # 1 loop to spit out packet and frame information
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

    def _version_codec_info(self):
        logger.info(f"PyAv location {av.__file__}, package version {av.__version__}")
        logger.info(f"PyAv uses ffmpeg version {av.ffmpeg_version_info}")
        logger.info(f"PyAv library versions: {av.library_versions}")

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
