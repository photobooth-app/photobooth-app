"""how a frame of a webcam becomes the live view, the video and the photo"""

import io
import logging
import math
import threading
import time
from dataclasses import dataclass
from typing import cast

import av
import numpy as np
import simplejpeg
from av.video.codeccontext import VideoCodecContext
from av.video.reformatter import ColorRange, Interpolation, VideoReformatter

from ...camera.driver import Mode, Picture
from ...camera.video import decode_jpeg, yuv420

logger = logging.getLogger(__name__)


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


class LiveView:
    """
    The camera delivers one stream, the smaller live view and video pictures are calculated from it. It may run in
    another resolution for videos than for photos. This holds the resolutions, shared by the pictures of the camera.
    """

    FACTORS = (8, 4, 2, 1)
    VIDEO_WANTED_HOLD = 1.0  # seconds a video frame counts as wanted after it was asked for

    def __init__(
        self, photo_size: tuple[int, int], video_size: tuple[int, int], reduce_factor: int, photo_framerate: int = 0, video_framerate: int = 0
    ):
        self.photo_size = photo_size
        self.video_size = video_size if all(video_size) else photo_size
        self._reduce_factor = reduce_factor
        self._framerates = {Mode.STILL: photo_framerate, Mode.PREVIEW: video_framerate}
        self._video_wanted = -math.inf

    def size(self, mode: Mode) -> tuple[int, int]:
        """the resolution the camera runs with"""
        return self.photo_size if mode is Mode.STILL else self.video_size

    @property
    def switches(self) -> bool:
        """photos and videos are taken with different resolutions"""
        return self.photo_size != self.video_size

    def device_framerate(self, mode: Mode) -> int:
        """
        What the camera is asked for, 0 for its default. It may ignore that. Without switching the resolution the stream
        keeps running, restarting it only for the framerate would interrupt the live view, so it has to serve both modes.
        """
        if self.switches:
            return self._framerates[mode]

        rates = self._framerates.values()
        return 0 if 0 in rates else max(rates)

    def reduce_factor(self, size: tuple[int, int]) -> int:
        """The factor set applies to the photo resolution. A smaller stream is reduced less, not below the size that results."""
        if size == self.photo_size:
            return self._reduce_factor

        width = self.photo_size[0] // self._reduce_factor
        return next((factor for factor in self.FACTORS if size[0] // factor >= width), 1)

    def want_video(self):
        self._video_wanted = time.monotonic()

    @property
    def video_wanted(self) -> bool:
        return time.monotonic() - self._video_wanted < self.VIDEO_WANTED_HOLD


def target_preview_dimensions(width: int, height: int, reduce_factor: int) -> tuple[int, int]:
    # yuv420p requires even width and height
    target_w = max(2, (width // reduce_factor) & ~1)
    target_h = max(2, (height // reduce_factor) & ~1)
    return target_w, target_h


def encode_preview_frame(reformatter: VideoReformatter, frame: av.VideoFrame, src_color_range: int, reduce_factor: int) -> bytes:
    target_w, target_h = target_preview_dimensions(frame.width, frame.height, reduce_factor)
    size = {}
    if (target_w, target_h) != (frame.width, frame.height):
        size = {"width": target_w, "height": target_h, "interpolation": Interpolation.BILINEAR}

    reformatted = reformatter.reformat(
        frame,
        format="yuv420p",
        src_color_range=src_color_range,
        dst_color_range=ColorRange.JPEG,  # simplejpeg is full range
        **size,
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


def _decode_reduced(data: bytes, reduce_factor: int) -> av.VideoFrame:
    """the JPEG decoder of FFmpeg skips the detail not needed, which is much cheaper than scaling afterwards"""
    decoders = _thread_local.__dict__.setdefault("lowres_decoders", {})
    decoder = decoders.get(reduce_factor)
    if decoder is None:
        decoder = decoders[reduce_factor] = av.CodecContext.create("mjpeg", "r")
        decoder.thread_count = 1
        decoder.options = {"lowres": str(reduce_factor.bit_length() - 1)}
    try:
        return decoder.decode(av.Packet(data))[0]
    except Exception:
        del decoders[reduce_factor]
        raise


class PyavPreviewPicture(Picture):
    """
    A frame of the stream, delivering the reduced size for the live view and the video. The original packet is kept until
    a consumer asks for a conversion. While a video is recorded, both are made from one reduced frame, so the camera's
    frame is decoded once.
    """

    def __init__(self, data: bytes, stream: StreamFormat, reduce_factor: int, live_view: LiveView, timestamp: float | None = None):
        super().__init__(timestamp=timestamp)
        self.data = data
        self.stream = stream
        self.reduce_factor = reduce_factor
        self._live_view = live_view
        self._jpeg = data if stream.codec_name == "mjpeg" else None  # None: the stream is uncompressed
        # SimpleJPEG assumes full range. Leave explicit video-range conversion to PyAV.
        self._limited_range = stream.color_range == ColorRange.MPEG
        self._reduced: av.VideoFrame | None = None
        self._lock = threading.Lock()

    def _decode(self) -> av.VideoFrame:
        """the frame in the size of the stream, owned by the caller"""
        frame = decode_packet(self.data, self.stream)
        if self.stream.codec_name == "rawvideo" or self._limited_range:
            frame.color_range = self.stream.color_range
        return frame

    def _reduced_frame(self) -> av.VideoFrame:
        with self._lock:
            if self._reduced is None:
                if self._jpeg is not None and self.reduce_factor > 1:
                    frame = _decode_reduced(self._jpeg, self.reduce_factor)
                    if self._limited_range:
                        frame.color_range = ColorRange.MPEG
                    # the decoder rounds up, the size of the preview is rounded down
                    header_h, header_w, *_ = simplejpeg.decode_jpeg_header(self._jpeg)
                else:
                    frame = self._decode()
                    header_w, header_h = frame.width, frame.height
                width, height = target_preview_dimensions(header_w, header_h, self.reduce_factor)
                self._reduced = yuv420(frame, width, height)

            return self._reduced

    def to_jpeg(self) -> bytes:
        if self._jpeg is not None and self.reduce_factor == 1:
            return self._jpeg

        reformatter: VideoReformatter = _thread_local.__dict__.setdefault("reformatter", VideoReformatter())

        if self._live_view.video_wanted:
            frame = self._reduced_frame()
            return encode_preview_frame(reformatter, frame, frame.color_range, 1)

        # no video: decoding and scaling within libjpeg is the fastest way to a JPEG
        if self._jpeg is not None and not self._limited_range:
            preview = _scaled_mjpeg_preview(self._jpeg, self.reduce_factor)
            if preview is not None:
                return preview

        frame = self._decode()
        return encode_preview_frame(reformatter, frame, frame.color_range, self.reduce_factor)

    def to_video_frame(self) -> av.VideoFrame:
        self._live_view.want_video()
        source = self._reduced_frame()
        # the recorder owns its frame and changes it
        frame = av.VideoFrame(source.width, source.height, source.format.name)
        for src, dst in zip(source.planes, frame.planes, strict=True):  # their rows may be padded differently
            pixels = np.frombuffer(src, np.uint8).reshape(src.height, src.line_size)[:, : src.width]
            np.frombuffer(dst, np.uint8).reshape(dst.height, dst.line_size)[:, : dst.width] = pixels
        frame.color_range = source.color_range
        return frame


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
