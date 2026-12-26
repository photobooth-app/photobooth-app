import io
from pathlib import Path

import cv2
import numpy as np
import pytest
from PIL import Image

from .jpeg import check_jpeg, cv2_scale, pillow_scale, simplejpeg_scale, turbojpeg_native_scale, turbojpeg_scale


@pytest.mark.parametrize(
    "filename,scale",
    [
        pytest.param(filename, scale, marks=pytest.mark.benchmark(group=f"scale_{filename}_{method}"))
        for filename in ("input.jpg", "input_lores.jpg")
        for method, implementations in [
            ("bilinear", (pillow_scale, cv2_scale)),
            ("scaled_decode", (simplejpeg_scale, turbojpeg_scale)),
            ("native_sampling", (turbojpeg_native_scale,)),
        ]
        for scale in implementations
    ],
)
def test_scale(benchmark, filename, scale):
    data = (Path("src/tests/assets") / filename).read_bytes()
    result = benchmark(scale, data)
    with Image.open(io.BytesIO(data)) as img:
        size = (img.width // 2, img.height // 2)
        reference = np.asarray(img.resize(size, Image.Resampling.LANCZOS))
    rgb = check_jpeg(result, size, reencoded=scale is not turbojpeg_native_scale)
    benchmark.extra_info.update(output_bytes=len(result), psnr_db=cv2.PSNR(reference, rgb))
