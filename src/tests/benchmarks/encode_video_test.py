import io
import subprocess
from pathlib import Path

import av
import cv2
import numpy as np
import pytest
from PIL import Image

from .video import check_video, ffmpeg_options, transcode

FPS = 25
FRAMES = 200


def process_pyav(data, path, size):
    with av.open(io.BytesIO(data), format="mjpeg", options={"framerate": str(FPS)}) as source:
        transcode(source, path, size, FPS)


def process_ffmpeg(data, path, size):
    command = [
        "ffmpeg",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "mjpeg",
        "-framerate",
        str(FPS),
        "-i",
        "pipe:0",
        "-vf",
        f"scale={size[0]}:{size[1]}:in_range=pc:out_range=tv:flags=bilinear,format=yuv420p",
        "-color_range",
        "tv",
        *ffmpeg_options(FPS),
        str(path),
    ]
    subprocess.run(command, input=data, check=True)


@pytest.mark.parametrize("process", [process_ffmpeg, process_pyav])
@pytest.mark.benchmark(group="mjpeg_to_h264")
def test_encode_video(benchmark, tmp_path, process):
    jpeg = Path("src/tests/assets/input_lores.jpg").read_bytes()
    with Image.open(io.BytesIO(jpeg)) as image:
        size = image.size
    path = tmp_path / "output.mp4"
    benchmark(process, jpeg * FRAMES, path, size)
    check_video(path, size, FPS, FRAMES)
    benchmark.extra_info["output_bytes"] = path.stat().st_size
    # This fixture repeats one JPEG. All-intra encoding wastes bitrate and degrades later frames.
    reference = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert reference is not None
    with av.open(path) as output:
        scores = []
        keyframes = 0
        for index, frame in enumerate(output.decode(video=0)):
            keyframes += int(frame.key_frame)
            if index in (0, FRAMES // 2, FRAMES - 1):
                scores.append(cv2.PSNR(reference, frame.to_ndarray(format="bgr24")))
    benchmark.extra_info.update(keyframes=keyframes, min_sample_psnr_db=min(scores))
    assert keyframes == 1
    assert min(scores) > 40
