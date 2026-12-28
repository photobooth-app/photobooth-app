import cv2
import numpy as np
import pytest
from PIL import Image
from PIL.Image import Resampling

from tests import ASSETS_PATH


@pytest.mark.parametrize(
    "backend,mode",
    [
        pytest.param(backend, mode, id=f"{backend}-{name}", marks=pytest.mark.benchmark(group=f"resize_{family}"))
        for family, implementations in [
            ("nearest", [("pillow", "NEAREST", Resampling.NEAREST), ("opencv", "NEAREST_EXACT", cv2.INTER_NEAREST_EXACT)]),
            ("nearest_floor", [("opencv", "NEAREST", cv2.INTER_NEAREST)]),
            (
                "linear",
                [("pillow", "BILINEAR", Resampling.BILINEAR), ("opencv", "LINEAR", cv2.INTER_LINEAR), ("opencv", "EXACT", cv2.INTER_LINEAR_EXACT)],
            ),
            ("cubic", [("pillow", "BICUBIC", Resampling.BICUBIC), ("opencv", "CUBIC", cv2.INTER_CUBIC)]),
            ("area", [("pillow", "BOX", Resampling.BOX), ("opencv", "AREA", cv2.INTER_AREA)]),
            ("lanczos3", [("pillow", "LANCZOS", Resampling.LANCZOS)]),
            ("lanczos4", [("opencv", "LANCZOS4", cv2.INTER_LANCZOS4)]),
            ("hamming", [("pillow", "HAMMING", Resampling.HAMMING)]),
        ]
        for backend, name, mode in implementations
    ],
)
def test_resize(benchmark, backend, mode):
    with Image.open(ASSETS_PATH / "input.jpg") as source:
        image = source.convert("RGB")
    size = (image.width // 2, image.height // 2)
    if backend == "pillow":
        result = np.asarray(benchmark(image.resize, size, resample=mode))
    else:
        result = benchmark(cv2.resize, np.asarray(image), size, interpolation=mode)
    assert result.shape == (size[1], size[0], 3)
    reference = np.asarray(image.resize(size, Resampling.LANCZOS))
    benchmark.extra_info["psnr_vs_lanczos_db"] = cv2.PSNR(reference, result)
