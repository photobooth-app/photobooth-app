from fractions import Fraction

import av

BITRATE = 5_000_000
PRESET = "veryfast"


def ffmpeg_options(rate):
    return [
        "-an",
        "-c:v",
        "libx264",
        "-preset",
        PRESET,
        "-b:v",
        str(BITRATE),
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(rate),
        "-movflags",
        "+faststart",
    ]


def transcode(source, path, size, rate, thread_type="AUTO", threads=0):
    with av.open(path, mode="w", options={"movflags": "+faststart"}) as output:
        stream = output.add_stream("libx264", rate=rate, options={"preset": PRESET})
        codec = stream.codec_context
        codec.width, codec.height = size
        codec.bit_rate = BITRATE
        codec.pix_fmt = "yuv420p"
        codec.color_range = 1  # MPEG video range
        codec.thread_type = thread_type
        codec.thread_count = threads
        for index, frame in enumerate(source.decode(video=0)):
            scaled = frame.reformat(width=codec.width, height=codec.height, format="yuv420p", interpolation="BILINEAR", dst_color_range="MPEG")
            # Let x264 choose frame types instead of inheriting all-I frames from MJPEG.
            scaled.pict_type = av.video.frame.PictureType.NONE
            scaled.pts = index
            scaled.time_base = Fraction(1, rate)
            output.mux(stream.encode(scaled))
        output.mux(stream.encode())


def check_video(path, size, rate, count):
    with av.open(path) as output:
        assert len(output.streams) == 1
        stream = output.streams.video[0]
        assert stream.codec_context.name == "h264"
        assert (stream.codec_context.width, stream.codec_context.height) == size
        assert stream.codec_context.pix_fmt == "yuv420p"
        assert stream.average_rate == rate
        assert sum(1 for _ in output.decode(stream)) == count
        assert stream.duration is not None and stream.time_base is not None
        assert abs(stream.duration * stream.time_base - count / rate) < 1 / rate
