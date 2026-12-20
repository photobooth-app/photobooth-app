"""
Testing Mediaprocessing collage
"""

import logging
from pathlib import Path

import av
import pytest

from photobooth.services.mediaprocessing.context import VideoContext
from photobooth.services.mediaprocessing.pipeline import Pipeline
from photobooth.services.mediaprocessing.steps.video import BoomerangStep, LoopStep

from ..util import video_duration

logger = logging.getLogger(name=None)


def test_video_boomerang_stage():
    video_in = Path("src/tests/assets/video.mp4")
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
    video_in = Path("src/tests/assets/video.mp4")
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
