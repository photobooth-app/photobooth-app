import subprocess

import av
import pytest

from tests import ASSETS_PATH

from .video import check_video, ffmpeg_options, transcode

SOURCE = str(ASSETS_PATH / "video.mp4")


def scale_video(path, size, rate, thread_type, threads):
    if thread_type is None:
        command = [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-i",
            SOURCE,
            "-map",
            "0:v:0",
            "-vf",
            f"scale={size[0]}:{size[1]}:flags=bilinear,setpts=N/({rate}*TB)",
            *ffmpeg_options(rate),
            str(path),
        ]
        subprocess.run(command, check=True)
    else:
        with av.open(SOURCE) as source:
            codec = source.streams.video[0].codec_context
            codec.thread_type = thread_type
            codec.thread_count = threads
            transcode(source, path, size, rate, thread_type, threads)


@pytest.mark.parametrize(
    "thread_type,threads",
    [pytest.param(None, 0, id="ffmpeg")] + [(mode, count) for mode in ("NONE", "AUTO", "FRAME", "SLICE") for count in (0, 16)],
)
@pytest.mark.benchmark(group="scalevideo")
def test_scale_video(benchmark, tmp_path, thread_type, threads):
    with av.open(SOURCE) as source:
        stream = source.streams.video[0]
        rate = stream.average_rate
        codec = stream.codec_context
        size = (500, 2 * round(250 * codec.height / codec.width))
        count = sum(1 for _ in source.decode(stream))
    path = tmp_path / "output.mp4"
    benchmark(scale_video, path, size, rate, thread_type, threads)
    check_video(path, size, rate, count)
    benchmark.extra_info["output_bytes"] = path.stat().st_size
