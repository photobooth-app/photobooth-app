import io
from pathlib import Path

import piexif
import pytest
from PIL import Image, ImageOps

from ..tests.util import get_exiforiented_jpeg

TRANSFORMS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


def transpose_pillow(jpeg):
    with Image.open(io.BytesIO(jpeg)) as img:
        return ImageOps.exif_transpose(img)


def transpose_piexif(jpeg):
    orientation = piexif.load(jpeg)["0th"][piexif.ImageIFD.Orientation]
    with Image.open(io.BytesIO(jpeg)) as img:
        result = img.transpose(TRANSFORMS[orientation])
        result.info.pop("exif", None)
        return result


@pytest.mark.parametrize("transpose", [transpose_pillow, transpose_piexif])
@pytest.mark.benchmark(group="transpose")
def test_transpose(benchmark, transpose):
    source = Path("src/tests/assets/input_lores.jpg").read_bytes()
    jpeg = get_exiforiented_jpeg(io.BytesIO(source), 5).getvalue()
    result = benchmark(transpose, jpeg)
    with Image.open(io.BytesIO(source)) as img:
        expected = img.transpose(Image.Transpose.TRANSPOSE)
        assert result.size == expected.size and result.tobytes() == expected.tobytes()
    assert piexif.ImageIFD.Orientation not in result.getexif()
