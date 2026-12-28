"""
Testing Mediaprocessing collage
"""

import logging
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import av
import pytest

from photobooth.services.mediaprocessing.context import VideoContext
from photobooth.services.mediaprocessing.pipeline import Pipeline
from photobooth.services.mediaprocessing.steps.video import BoomerangStep, LoopStep
from tests import ASSETS_PATH

from ..util import video_duration

logger = logging.getLogger(name=None)


def test_video_boomerang_stage():
    video_in = ASSETS_PATH / "video.mp4"
    boomerang_speed = 3

    context = VideoContext(video_in)
    steps = [BoomerangStep(boomerang_speed)]
    pipeline = Pipeline[VideoContext](*steps)
    pipeline(context)
    assert context.video_processed
    video_out = context.video_processed

    # boomerang reverses video so double length
    in_dur = video_duration(video_in)
    out_dur = video_duration(video_out)

    assert out_dur == pytest.approx(in_dur * 2.0 * (1.0 / boomerang_speed), abs=0.5)

    with av.open(video_in) as container_in, av.open(video_out) as container_out:
        input_video = container_in.streams.video[0]
        output_video = container_out.streams.video[0]
        assert input_video.frames * 2 - 2 == output_video.frames
        assert input_video.codec_context.codec.id == output_video.codec_context.codec.id

        logger.warning(container_in.format)
        logger.warning(container_in.bit_rate)
        logger.warning(container_in.options)
        logger.warning(container_in.container_options)
        logger.warning(input_video)
        logger.warning(input_video.frames)
        logger.warning(input_video.time_base)
        logger.warning(input_video.guessed_rate)
        logger.warning(input_video.base_rate)
        logger.warning(input_video.average_rate)
        logger.warning(input_video.codec_context.codec)
        logger.warning(input_video.codec_context)
        logger.warning(input_video.metadata)
        logger.warning(input_video.duration)
        logger.warning(input_video.frames)
        logger.warning(input_video.type)

        logger.warning(input_video.codec_context.height)
        logger.warning(input_video.codec_context.width)
        logger.warning(input_video.codec_context.framerate)
        logger.warning(input_video.codec_context.rate)
        logger.warning(input_video.codec_context.pix_fmt)


def test_video_loop_stage():
    video_in = ASSETS_PATH / "video.mp4"
    loops = 3  # will add 2 loops, so total 3 loops in resulting video

    context = VideoContext(video_in)
    steps = [LoopStep(loops)]
    pipeline = Pipeline[VideoContext](*steps)
    pipeline(context)
    assert context.video_processed
    video_out = context.video_processed

    # boomerang reverses video so double length
    in_dur = video_duration(video_in)
    out_dur = video_duration(video_out)

    assert out_dur == pytest.approx(in_dur * loops, abs=0.5 * loops)


def test_boomerang_clone_frame_handles_smaller_src_stride():
    class _TightPlane(bytes):
        """subclass of bytes to support the buffer protocol also before python 3.12, which introduced __buffer__"""

        width: int
        height: int
        line_size: int

        def __new__(cls, width: int, height: int, data: bytes):
            plane = super().__new__(cls, data)
            plane.width = plane.line_size = width
            plane.height = height
            return plane

    class _FakeFormat:
        name = "yuv420p"

    class _FakeFrame:
        width = 18
        height = 8
        format = _FakeFormat()

        def __init__(self):
            y_bytes = bytes((row * 18 + col) % 256 for row in range(8) for col in range(18))
            u_bytes = bytes((row * 9 + col + 50) % 256 for row in range(4) for col in range(9))
            v_bytes = bytes((row * 9 + col + 100) % 256 for row in range(4) for col in range(9))
            self.planes = [_TightPlane(18, 8, y_bytes), _TightPlane(9, 4, u_bytes), _TightPlane(9, 4, v_bytes)]

    from typing import cast

    src = _FakeFrame()
    cloned = BoomerangStep._clone_frame(cast(av.VideoFrame, src))

    assert cloned.width == 18
    assert cloned.height == 8
    # PyAV typically aligns destination planes to >= 32 bytes, larger than src line_size (18)
    dst_y = memoryview(cloned.planes[0])
    dst_stride = cloned.planes[0].line_size
    for row in range(8):
        expected = bytes((row * 18 + col) % 256 for col in range(18))
        assert bytes(dst_y[row * dst_stride : row * dst_stride + 18]) == expected


def test_boomerang_validates_speed_and_cleans_up_on_short_video(tmp_path: Path):
    with pytest.raises(ValueError, match="boomerang_speed"):
        Pipeline[VideoContext](BoomerangStep(0))(VideoContext(ASSETS_PATH / "video.mp4"))

    short_video = tmp_path / "short.mp4"
    with av.open(short_video, mode="w") as out:
        stream = out.add_stream("h264", rate=10)
        stream.codec_context.width = 32
        stream.codec_context.height = 32
        stream.codec_context.pix_fmt = "yuv420p"
        for i in range(2):
            frame = av.VideoFrame(32, 32, "yuv420p")
            frame.pts = i
            for pkt in stream.encode(frame):
                out.mux(pkt)
        for pkt in stream.encode(None):
            out.mux(pkt)

    before = set(Path("tmp").glob("boomerang_*.mp4"))
    with pytest.raises(RuntimeError, match="Video too short"):
        Pipeline[VideoContext](BoomerangStep(2))(VideoContext(short_video))
    after = set(Path("tmp").glob("boomerang_*.mp4"))
    assert after == before


@pytest.mark.parametrize("trim", [True, False])
@pytest.mark.parametrize("speed", [0.5, 1, 2])
def test_boomerang_mirrors_capture_intervals(tmp_path: Path, trim: bool, speed: float):
    # The first pictures arrive at 25 fps, then the camera drops to 10 fps.
    ticks = [4, 8, 18, 28, 38, 48, 58, 68]
    path = tmp_path / "input.mp4"
    with av.open(path, "w") as out:
        stream = out.add_stream("h264", rate=25)
        stream.codec_context.width = stream.codec_context.height = 32
        stream.codec_context.pix_fmt = "yuv420p"
        stream.codec_context.time_base = Fraction(1, 100)
        stream.codec_context.max_b_frames = 0
        for i, pts in enumerate(ticks):
            frame = av.VideoFrame(32, 32, "yuv420p")
            for index, plane in enumerate(frame.planes):
                plane.update(bytes([32 + i * 20 if index == 0 else 128]) * plane.buffer_size)
            frame.pts = pts
            frame.time_base = stream.codec_context.time_base
            out.mux(stream.encode(frame))
        out.mux(stream.encode())

    context = VideoContext(path)
    Pipeline[VideoContext](BoomerangStep(speed, drop_first_last=trim))(context)
    assert context.video_processed
    with av.open(context.video_processed) as video:
        frames = list(video.decode(video=0))
        values = [round((float(f.to_ndarray(format="gray").mean()) - 19) / 23) for f in frames]
        times = [float(f.time) for f in frames if f.time is not None]

    forward = list(range(len(ticks)))
    assert values == forward + (forward[-2:0:-1] if trim else forward[::-1])
    intervals = [b - a for a, b in pairwise(times)]
    expected = [4, 10, 10, 10, 10, 10, 10]
    reverse = expected[:0:-1] if trim else [4, *reversed(expected)]
    assert intervals == pytest.approx([dt / (100 * speed) for dt in expected + reverse], abs=0.0001)
