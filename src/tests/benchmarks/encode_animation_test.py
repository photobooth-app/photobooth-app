import io
from fractions import Fraction

import av
import cv2
import numpy as np
import pytest
from PIL import Image

# Whole centiseconds avoid rounding frame delays in GIF.
FPS = 10
DELAY_MS = 1000 // FPS


@pytest.fixture
def dummy_images():
    with Image.open("src/tests/assets/input_lores.jpg") as source:
        original = source.convert("RGB")
    return [original, original.rotate(180)] * 3


def pillow_encode(images, fmt, options):
    output = io.BytesIO()
    images[0].save(output, format=fmt, save_all=True, append_images=images[1:], duration=DELAY_MS, loop=0, **options)
    return output.getvalue()


def pyav_encode(images, fmt, options):
    codec, pixel_format, settings = options
    output = io.BytesIO()
    with av.open(output, mode="w", format=fmt) as container:
        stream = container.add_stream(codec, rate=FPS, options=settings.copy())
        stream.codec_context.width, stream.codec_context.height = images[0].size
        stream.codec_context.pix_fmt = pixel_format
        stream.codec_context.time_base = Fraction(1, FPS)
        for index, image in enumerate(images):
            frame = av.VideoFrame.from_image(image).reformat(format=pixel_format)
            frame.pts = index
            frame.time_base = Fraction(1, FPS)
            container.mux(stream.encode(frame))
        container.mux(stream.encode())
    return output.getvalue()


# AV1 encoders have different speed and rate controls. Keep their results separate.
@pytest.mark.parametrize(
    "encode,fmt,options",
    [
        pytest.param(encode, fmt, options, id=f"{group}-{encode.__name__}", marks=pytest.mark.benchmark(group=f"animation_{group}"))
        for group, encode, fmt, options in [
            ("gif_adaptive_palette", pillow_encode, "gif", {"optimize": False}),
            ("gif_fixed_palette", pyav_encode, "gif", ("gif", "rgb8", {})),
            ("webp", pillow_encode, "webp", {"quality": 85, "method": 4, "lossless": False}),
            ("webp", pyav_encode, "webp", ("libwebp", "yuv420p", {"quality": "85", "compression_level": "4", "lossless": "0"})),
            ("avif_pillow", pillow_encode, "avif", {"quality": 85, "speed": 10}),
            ("avif_svt", pyav_encode, "avif", ("libsvtav1", "yuv420p10le", {"crf": "26", "preset": "10", "svtav1-params": "tune=0"})),
            ("mp4", pyav_encode, "mp4", ("libx264", "yuv420p", {"crf": "28", "preset": "veryfast"})),
        ]
    ],
)
def test_encode_animation(benchmark, dummy_images, encode, fmt, options):
    data = benchmark(encode, dummy_images, fmt, options)
    benchmark.extra_info["output_bytes"] = len(data)
    if fmt == "mp4":
        with av.open(io.BytesIO(data)) as container:
            frames = list(container.decode(video=0))
            assert len(frames) == len(dummy_images)
            assert all((frame.width, frame.height) == dummy_images[0].size for frame in frames)
            assert container.streams.video[0].average_rate == FPS
    else:
        with Image.open(io.BytesIO(data)) as animation:
            assert animation.format == fmt.upper()
            assert animation.size == dummy_images[0].size
            assert animation.n_frames == len(dummy_images)
            scores = []
            for index in range(animation.n_frames):
                animation.seek(index)
                animation.load()
                assert animation.info["duration"] == DELAY_MS
                rgb = np.asarray(animation.convert("RGB"))
                scores.append(cv2.PSNR(np.asarray(dummy_images[index]), rgb))
            benchmark.extra_info["mean_frame_psnr_db"] = sum(scores) / len(scores)
