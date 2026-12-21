from __future__ import annotations

import logging
import shutil
import uuid
from fractions import Fraction
from pathlib import Path

import av
import av.codec.context

from ..context import VideoContext
from ..pipeline import NextStep, PipelineStep

logger = logging.getLogger(__name__)


class LoopStep(PipelineStep):
    def __init__(self, loops: int) -> None:
        self.loops: int = loops

    def __call__(self, context: VideoContext, next_step: NextStep) -> None:
        input_path = Path(context.video_in)
        output_path = Path("tmp", f"loop_{uuid.uuid4().hex}").with_suffix(".mp4")

        if self.loops < 1:
            raise ValueError("loops must be at least 1")
        elif self.loops == 1:
            shutil.copy(input_path, output_path)

            context.video_processed = output_path
            next_step(context)

            return  # exit early.

        with av.open(input_path) as input, av.open(output_path, mode="w", options={"movflags": "faststart"}) as output:
            in_stream = input.streams.video[0]
            out_stream = output.add_stream_from_template(template=in_stream)

            # compute duration in ticks; it is assumed that pts and dts have same duration, TODO: verify.
            dts_values = [p.dts for p in input.demux(in_stream) if p.dts is not None]
            duration_ts = max(dts_values) - min(dts_values)

            in_fps = in_stream.base_rate or in_stream.average_rate
            assert in_fps is not None, "could not determine the input video fps."
            assert in_stream.time_base is not None, "could not determine the input video time_base."
            frame_duration_s = 1 / in_fps
            frame_duration_ts = int(frame_duration_s / in_stream.time_base)

            # --- PASS 2: loop packets ---
            input.seek(0)
            for loop_index in range(self.loops):
                ts_offset = loop_index * (duration_ts + frame_duration_ts)

                for packet in input.demux(in_stream):
                    if packet.size == 0:  # https://pyav.basswood.io/docs/stable/cookbook/basics.html
                        continue
                    if packet.dts is None or packet.pts is None:
                        continue

                    packet.stream = out_stream
                    packet.pts = packet.pts + ts_offset
                    packet.dts = packet.dts + ts_offset

                    output.mux(packet)

                input.seek(0)

        context.video_processed = output_path
        next_step(context)


class BoomerangStep(PipelineStep):
    def __init__(self, boomerang_speed: float, drop_first_last: bool = True) -> None:
        self.boomerang_speed: float = boomerang_speed
        self.drop_first_last: bool = drop_first_last

    @staticmethod
    def _clone_frame(f: av.VideoFrame) -> av.VideoFrame:
        """Clone the frame so forward and backward encoding use fresh frames.

        During encoding pts/dts and internal metadata can be mutated, causing the
        second pass to fail. Respecting each plane's line_size avoids reading past
        the source buffer when destination padding exceeds source stride.
        """
        new = av.VideoFrame(f.width, f.height, f.format.name)

        for dst, src in zip(new.planes, f.planes, strict=True):
            src_mv = memoryview(src)
            dst_mv = memoryview(dst)

            src_stride = src.line_size
            dst_stride = dst.line_size
            copy_width = min(src_stride, dst_stride)

            for row in range(dst.height):
                src_start = row * src_stride
                dst_start = row * dst_stride
                dst_mv[dst_start : dst_start + copy_width] = src_mv[src_start : src_start + copy_width]

        return new

    def __call__(self, context: VideoContext, next_step: NextStep) -> None:
        if self.boomerang_speed <= 0:
            raise ValueError("boomerang_speed must be greater than 0")

        def encode_frame(f: av.VideoFrame, pts: int, offset_ts: int) -> None:
            fc = self._clone_frame(f)
            fc.pts = pts + offset_ts
            fc.dts = pts + offset_ts  # dts is derived from pts by pyav/ffmpeg usually, but we keep it safe...

            for packet in out_stream.encode(fc):
                output.mux(packet)

        input_path = Path(context.video_in)
        output_path = Path("tmp", f"boomerang_{uuid.uuid4().hex}").with_suffix(".mp4")

        try:
            # setup in/out containers
            with av.open(input_path) as input, av.open(output_path, mode="w", options={"movflags": "faststart"}) as output:
                # setup in/out streams
                in_stream = input.streams.video[0]
                in_stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO
                in_stream.codec_context.thread_count = 0

                in_time_base = in_stream.time_base
                in_fps = in_stream.average_rate or in_stream.guessed_rate or in_stream.codec_context.framerate or in_stream.base_rate
                if not in_time_base:
                    raise RuntimeError("cannot determine timebase of input stream")
                if not in_fps or in_fps <= 0:
                    raise RuntimeError("cannot determine framerate of input stream")

                frame_duration_ts = max(1, int((1 / in_fps) / in_time_base))
                in_time_base_fraction = Fraction(in_time_base.numerator, in_time_base.denominator)
                out_scaled_time_base = in_time_base_fraction / Fraction(self.boomerang_speed).limit_denominator(100)

                out_stream = output.add_stream("h264", rate=in_fps)
                out_stream.codec_context.width = in_stream.codec_context.width
                out_stream.codec_context.height = in_stream.codec_context.height
                out_stream.time_base = out_scaled_time_base
                out_stream.codec_context.pix_fmt = "yuv420p"
                out_stream.codec_context.options["tune"] = "zerolatency"  # Optional: faster encoding for real-time
                out_stream.codec_context.options["preset"] = "veryfast"
                out_stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO
                out_stream.codec_context.thread_count = 0
                out_stream.codec_context.time_base = out_scaled_time_base  # Critical to sync timebase for stream/codec!
                if in_stream.codec_context.bit_rate:
                    out_stream.codec_context.bit_rate = in_stream.codec_context.bit_rate

                # --- PASS 1: decode all frames into RAM ---
                # This is a bit memory intensive, but for small videos it should be fine.
                # decoded frames are correctly sorted by pts/dts, no need to sort manually.
                frames: list[av.VideoFrame] = [frame.reformat(format="yuv420p") for frame in input.decode(in_stream)]
                if len(frames) < 3:
                    raise RuntimeError("Video too short for boomerang")

                frames_pts: list[int] = [frame.pts if frame.pts is not None else i * frame_duration_ts for i, frame in enumerate(frames)]
                in_stream_duration = in_stream.duration
                if not in_stream_duration:
                    in_stream_duration = (frames_pts[-1] - frames_pts[0]) + frame_duration_ts

                # --- PASS 2: encode forward + reversed ---
                # forward: full video
                for i, f in enumerate(frames):
                    encode_frame(f, frames_pts[i], 0)

                # reverse: trimmed (no first, no last) #TODO: maybe not an option in the future...
                if self.drop_first_last:
                    middle_frames: list[av.VideoFrame] = frames[1:-1]
                    middle_pts = frames_pts[1:-1]
                    # subtract 1 frame duration to account for the removed frame if drop_first_last is True
                    offset_ts = in_stream_duration - frame_duration_ts
                else:
                    middle_frames = frames
                    middle_pts = frames_pts
                    offset_ts = in_stream_duration

                for i, f in enumerate(reversed(middle_frames)):
                    encode_frame(f, middle_pts[i], offset_ts)

                # flush encoder
                for packet in out_stream.encode(None):
                    output.mux(packet)
        except Exception:
            output_path.unlink(missing_ok=True)
            raise

        context.video_processed = output_path
        next_step(context)
