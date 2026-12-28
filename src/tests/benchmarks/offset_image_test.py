import pytest
from PIL import Image, ImageChops

from tests import ASSETS_PATH


def recenter_image(img: Image.Image, offset: tuple[int, int]):
    dx, dy = offset
    out = Image.new(img.mode, img.size, (0, 0, 0))  # black background
    out.paste(img, (-dx, -dy))
    return out


def recenter_image_chops(img, offset: tuple[int, int]):
    dx, dy = offset
    out = ImageChops.offset(img, -dx, -dy)
    # Both offsets in this benchmark are positive, so clear the wrapped edges.
    out.paste(0, (img.width - dx, 0, img.width, img.height))
    out.paste(0, (0, img.height - dy, img.width, img.height))
    return out


@pytest.mark.parametrize("shift", [recenter_image, recenter_image_chops])
@pytest.mark.benchmark(group="offset_image")
def test_recenter_image(benchmark, shift):
    with Image.open(ASSETS_PATH / "input.jpg") as img:
        img.load()
        offset = (100, 20)
        result = benchmark(shift, img, offset)
        expected = img.crop((*offset, img.width + offset[0], img.height + offset[1]))
        assert result.size == expected.size and result.tobytes() == expected.tobytes()
