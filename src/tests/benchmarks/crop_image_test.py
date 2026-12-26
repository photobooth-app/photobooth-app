import io
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from .jpeg import check_jpeg, cv2_encode, pillow_encode, turbojpeg

# Align to JPEG MCU boundaries so lossless cropping preserves the requested region.
X = Y = 16
SIDE = 512
BOX = (X, Y, X + SIDE, Y + SIDE)


def turbojpeg_crop(data):
    return turbojpeg.crop(data, X, Y, SIDE, SIDE, copynone=True)


def pillow_crop(data):
    with Image.open(io.BytesIO(data)) as img:
        return pillow_encode(img.crop(BOX))


def cv2_crop(data):
    bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert bgr is not None
    return cv2_encode(bgr[Y : Y + SIDE, X : X + SIDE])


@pytest.mark.parametrize(
    "filename,crop",
    [
        pytest.param(filename, crop, marks=pytest.mark.benchmark(group=f"crop_{filename}_{'lossless' if crop is turbojpeg_crop else 'q85'}"))
        for filename in ("input.jpg", "input_lores.jpg")
        for crop in (turbojpeg_crop, pillow_crop, cv2_crop)
    ],
)
def test_crop(benchmark, filename, crop):
    data = (Path("src/tests/assets") / filename).read_bytes()
    result = benchmark(crop, data)
    rgb = check_jpeg(result, (SIDE, SIDE), reencoded=crop is not turbojpeg_crop)
    with Image.open(io.BytesIO(data)) as source:
        benchmark.extra_info["psnr_db"] = cv2.PSNR(np.asarray(source.crop(BOX)), rgb)
