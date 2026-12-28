import subprocess
from fractions import Fraction

import av
import cv2
import numpy as np
import pytest
from PIL import Image, ImageSequence

from tests import ASSETS_PATH

SIZE = (1000, 562)
FPS = 5
DELAY_MS = 1000 // FPS


@pytest.fixture
def animation(tmp_path):
    path = tmp_path / "input.gif"
    with Image.open(ASSETS_PATH / "input.jpg") as source:
        base = source.resize((1920, 1080))
    frames = [base, base.rotate(180)] * 3
    base.save(path, save_all=True, append_images=frames[1:], duration=DELAY_MS, loop=0)
    return path


def ffmpeg_scale(source, output, interpolation="bicubic", pipe=False):
    filters = f"scale={SIZE[0]}:{SIZE[1]}:flags={interpolation},split[a][b];[a]palettegen[p];[b][p]paletteuse"
    command = [
        "ffmpeg",
        "-loglevel",
        "error",
        "-y",
        "-f",
        "gif",
        "-i",
        "pipe:0" if pipe else str(source),
        "-vf",
        filters,
        "-loop",
        "0",
        str(output),
    ]
    subprocess.run(command, input=source.read_bytes() if pipe else None, check=True)


def pil_scale(source, output):
    with Image.open(source) as gif:
        frames = [frame.convert("RGB").resize(SIZE, Image.Resampling.BICUBIC) for frame in ImageSequence.Iterator(gif)]
    frames[0].save(output, save_all=True, append_images=frames[1:], duration=DELAY_MS, loop=0)


def pyav_rescale_gif(source, output):
    with av.open(source) as gif, av.open(output, mode="w") as container:
        stream = container.add_stream("gif", rate=FPS)
        stream.codec_context.width, stream.codec_context.height = SIZE
        stream.codec_context.pix_fmt = "rgb8"
        stream.codec_context.time_base = Fraction(1, FPS)
        for index, frame in enumerate(gif.decode(video=0)):
            scaled = frame.reformat(width=SIZE[0], height=SIZE[1], format="rgb8", interpolation="BICUBIC")
            scaled.pts = index
            scaled.time_base = Fraction(1, FPS)
            container.mux(stream.encode(scaled))
        container.mux(stream.encode())


@pytest.mark.parametrize(
    "scale,options",
    [
        pytest.param(ffmpeg_scale, {}, id="ffmpeg"),
        pytest.param(ffmpeg_scale, {"pipe": True}, id="ffmpeg_stdin"),
        pytest.param(pil_scale, {}, id="pillow"),
    ],
)
@pytest.mark.benchmark(group="scalegif_bicubic_adaptive_palette")
def test_scalegif(benchmark, animation, tmp_path, scale, options):
    check_scale(benchmark, animation, tmp_path, scale, options)


@pytest.mark.benchmark(group="scalegif_bicubic_fixed_palette")
def test_scalegif_pyav(benchmark, animation, tmp_path):
    check_scale(benchmark, animation, tmp_path, pyav_rescale_gif, {})


@pytest.mark.benchmark(group="scalegif_lanczos_adaptive_palette")
def test_scalegif_lanczos(benchmark, animation, tmp_path):
    check_scale(benchmark, animation, tmp_path, ffmpeg_scale, {"interpolation": "lanczos"})


def check_scale(benchmark, animation, tmp_path, scale, options):
    output = tmp_path / "output.gif"
    benchmark(scale, animation, output, **options)
    benchmark.extra_info["output_bytes"] = output.stat().st_size
    with Image.open(output) as gif, Image.open(animation) as source:
        assert gif.size == SIZE
        scores = []
        for original, frame in zip(ImageSequence.Iterator(source), ImageSequence.Iterator(gif), strict=True):
            assert frame.info["duration"] == DELAY_MS
            reference = original.convert("RGB").resize(SIZE, Image.Resampling.LANCZOS)
            scores.append(cv2.PSNR(np.asarray(reference), np.asarray(frame.convert("RGB"))))
        assert len(scores) == 6
        benchmark.extra_info["mean_frame_psnr_db"] = sum(scores) / len(scores)
