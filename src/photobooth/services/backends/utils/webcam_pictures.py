"""how a frame of a webcam becomes the live view, the video and the photo"""

import io
import logging
import threading
from dataclasses import dataclass
from typing import cast

import av
import simplejpeg
from av.video.codeccontext import VideoCodecContext
from av.video.reformatter import ColorRange, Interpolation, VideoReformatter

from ...camera.driver import Picture
from ...camera.modes import fit, reduced_size
from ...camera.video import REFORMAT_THREADS, copy_video_frame, decode_jpeg, get_reformatter, yuv420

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


def encode_preview_frame(reformatter: VideoReformatter, frame: av.VideoFrame, src_color_range: int, reduce_factor: int) -> bytes:
    target_w, target_h = reduced_size(frame.width, frame.height, reduce_factor)
    size = {}
    if (target_w, target_h) != (frame.width, frame.height):
        size = {"width": target_w, "height": target_h, "interpolation": Interpolation.BILINEAR}

    reformatted = reformatter.reformat(
        frame,
        format="yuv420p",
        src_color_range=src_color_range,
        threads=REFORMAT_THREADS,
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
        target_w, target_h = reduced_size(width, height, reduce_factor)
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
    """
    A frame of the stream, delivering the reduced size for the live view and the video. The original packet is kept until
    a consumer asks for a conversion. While a video is recorded, both are made from one reduced frame, so the camera's
    frame is decoded once.
    """

    def __init__(
        self, data: bytes, stream: StreamFormat, reduce_factor: int, timestamp: float | None = None, *, fit_into: tuple[int, int] | None = None
    ):
        super().__init__(timestamp=timestamp)
        self.data = data
        self.stream = stream
        self.reduce_factor = reduce_factor
        self._fit_into = fit_into  # a larger frame is scaled into this size before the factor applies, keeping its shape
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

    def _size_of(self, width: int, height: int) -> tuple[int, int]:
        """of the preview and the video made from a frame of this size"""
        if self._fit_into:
            width, height = fit((width, height), self._fit_into)
        return reduced_size(width, height, self.reduce_factor)

    def _video_frame(self) -> av.VideoFrame:
        if self._jpeg is not None and (self.reduce_factor > 1 or self._fit_into):
            try:
                height, width, *_ = simplejpeg.decode_jpeg_header(self._jpeg)
            except (ValueError, RuntimeError):
                # Some cameras deliver JPEGs only FFmpeg understands.
                frame = self._decode()
            else:
                target = self._size_of(width, height)
                # Decode at the nearest native scale that still covers both target dimensions.
                factor = next((f for f in (8, 4, 2) if width >= target[0] * f and height >= target[1] * f), 1)
                frame = decode_jpeg(self._jpeg, reduce_factor=factor)
                if self._limited_range:
                    frame.color_range = ColorRange.MPEG
                return yuv420(frame, *target)
        else:
            frame = self._decode()
        return yuv420(frame, *self._size_of(frame.width, frame.height))

    def _shared_frame(self) -> av.VideoFrame:
        with self._lock:
            if self._reduced is None:
                self._reduced = self._video_frame()
            return self._reduced

    @property
    def _passthrough(self) -> bool:
        return self._jpeg is not None and self.reduce_factor == 1 and self._fit_into is None

    def to_jpeg(self) -> bytes:
        if self._passthrough:
            return self.data

        if self.video_requested or self._fit_into:
            frame = self._shared_frame()
            return encode_preview_frame(get_reformatter(ColorRange.JPEG), frame, frame.color_range, 1)

        if self._jpeg is not None and not self._limited_range:
            preview = _scaled_mjpeg_preview(self._jpeg, self.reduce_factor)
            if preview is not None:
                return preview

        frame = self._decode()
        return encode_preview_frame(get_reformatter(ColorRange.JPEG), frame, frame.color_range, self.reduce_factor)

    def to_video_frame(self) -> av.VideoFrame:
        if self._passthrough or not self.video_requested:
            return self._video_frame()
        # The recorder changes metadata on the frame, while the preview may still be reading it.
        return copy_video_frame(self._shared_frame())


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
