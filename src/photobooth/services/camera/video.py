"""Frame conversions with separate codec instances for preview and recording threads."""

import threading

import av
import numpy as np
from av.video.reformatter import ColorRange, VideoReformatter

_local = threading.local()
# Avoid FFmpeg starting a worker per CPU for each conversion. Two keep full-resolution frames responsive.
REFORMAT_THREADS = 2


def decode_jpeg(data: bytes, *, reduce_factor: int = 1) -> av.VideoFrame:
    decoders = _local.__dict__.setdefault("decoders", {})
    decoder = decoders.get(reduce_factor)
    if decoder is None:
        decoder = av.CodecContext.create("mjpeg", "r")
        decoder.thread_count = 1
        if reduce_factor > 1:
            decoder.options = {"lowres": str(reduce_factor.bit_length() - 1)}
        decoders[reduce_factor] = decoder
    try:
        return decoder.decode(av.Packet(data))[0]
    except Exception:
        del decoders[reduce_factor]
        raise


def get_reformatter(output_range: ColorRange) -> VideoReformatter:
    # Alternating JPEG and video on one thread must not rebuild swscale's conversion context each time.
    formatters = _local.__dict__.setdefault("formatters", {})
    if output_range not in formatters:
        formatters[output_range] = VideoReformatter()
    return formatters[output_range]


def yuv420(frame: av.VideoFrame, width: int, height: int) -> av.VideoFrame:
    """H.264 uses limited range, while JPEG usually supplies full range."""
    if frame.format.name == "yuv420p" and frame.color_range == ColorRange.MPEG and (frame.width, frame.height) == (width, height):
        return frame

    return get_reformatter(ColorRange.MPEG).reformat(
        frame,
        width=width,
        height=height,
        threads=REFORMAT_THREADS,
        format="yuv420p",
        src_color_range=frame.color_range,
        dst_color_range=ColorRange.MPEG,
    )


def _orient(array: np.ndarray, orientation: int) -> np.ndarray:
    if orientation in (5, 6, 7, 8):
        array = array.swapaxes(0, 1)
    if orientation in (2, 3, 6, 7):
        array = array[:, ::-1]
    if orientation in (3, 4, 7, 8):
        array = array[::-1]
    return array


def copy_video_frame(frame: av.VideoFrame, orientation: int = 1) -> av.VideoFrame:
    # Rotate each plane directly, without a round trip through RGB.
    w, h = frame.width, frame.height
    if orientation >= 5:
        w, h = h, w
    rotated = av.VideoFrame(w, h, "yuv420p")
    for src, dst in zip(frame.planes, rotated.planes, strict=True):
        pixels = np.frombuffer(src, np.uint8).reshape(src.height, src.line_size)[:, : src.width]
        target = np.frombuffer(dst, np.uint8).reshape(dst.height, dst.line_size)[:, : dst.width]
        target[:] = _orient(pixels, orientation)
    rotated.color_range = frame.color_range
    return rotated


def prepare_video_frame(frame: av.VideoFrame, orientation: int) -> av.VideoFrame:
    """Apply the camera orientation and crop to even dimensions for H.264."""
    w, h = frame.width, frame.height
    if min(w, h) < 2:
        raise ValueError(f"Frame dimensions {(w, h)} are too small for video encoding")
    if w % 2 or h % 2:
        # Crop after rotation, just like the live view. Odd chroma planes cannot be reshaped directly.
        rgb = _orient(frame.to_ndarray(format="rgb24"), orientation)
        h, w = rgb.shape[:2]
        frame = av.VideoFrame.from_numpy_buffer(np.ascontiguousarray(rgb[: h & ~1, : w & ~1]), format="rgb24")
        orientation = 1

    frame = yuv420(frame, frame.width, frame.height)
    if orientation != 1:
        frame = copy_video_frame(frame, orientation)

    # MJPEG marks every picture as intra. Let the H.264 encoder choose its own keyframes.
    frame.pict_type = av.video.frame.PictureType.NONE
    return frame
