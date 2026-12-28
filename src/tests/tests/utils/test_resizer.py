import logging
from pathlib import Path
from unittest.mock import patch

import av
import pytest
from PIL import Image, ImageOps, ImageSequence

import photobooth.utils.media_resizer as mr
from photobooth.utils.media_encode import encode
from tests import ASSETS_PATH

from ..util import dummy_animation, get_exiforiented_jpeg, get_jpeg

logger = logging.getLogger(name=None)


def test_resize_jpg(tmp_path):
    input = ASSETS_PATH / "input.jpg"
    output = tmp_path / "output.jpg"

    mr.resize_jpeg(filepath_in=input, filepath_out=output, scaled_min_length=100)

    with Image.open(output) as img:
        img.verify()


@pytest.mark.parametrize("method", ["bilinear", "bicubic", "lanczos"])
def test_resize_jpeg_resampling(tmp_path, method):
    source = tmp_path / "source.jpg"
    output = tmp_path / "output.jpg"
    source.write_bytes(get_exiforiented_jpeg(get_jpeg((600, 400)), 6).getvalue())

    with patch.object(Image.Image, "thumbnail", autospec=True, side_effect=Image.Image.thumbnail) as thumbnail:
        mr.resize(source, output, 300, resampling=method)
        assert thumbnail.call_args.kwargs["resample"] == Image.Resampling[method.upper()]

    with Image.open(output) as image:
        assert ImageOps.exif_transpose(image).size == (200, 300)


def test_resize_jpeg_decodes_at_reduced_size(tmp_path):
    source = tmp_path / "source.jpg"
    output = tmp_path / "output.jpg"
    source.write_bytes(get_jpeg((800, 450)).getvalue())  # 16:9, thumbnail() alone would decode all pixels
    decoded = []
    thumbnail = Image.Image.thumbnail

    def spy(image, *args, **kwargs):
        decoded.append(image.size)
        thumbnail(image, *args, **kwargs)

    with patch.object(Image.Image, "thumbnail", spy):
        mr.resize(source, output, 300, resampling="bicubic")

    assert decoded == [(400, 225)]
    with Image.open(output) as image:
        assert image.size[0] == 300


def test_resize_gif_pillow(tmp_path):
    # testing gif with pillow because it's still around, but too slow compared to pyav.
    input = tmp_path / "anim.gif"
    output = tmp_path / "animation.gif"
    dummy_animation(input)

    mr.resize_webp_avif_gif_pillow(filepath_in=input, filepath_out=output, scaled_min_length=100)

    with Image.open(output) as img:
        img.verify()


def test_resize_gif_pyav(tmp_path):
    input = tmp_path / "anim.gif"
    output = tmp_path / "animation.gif"
    dummy_animation(input)

    mr.resize_gif_pyav(filepath_in=input, filepath_out=output, scaled_min_length=100)

    with Image.open(output) as img:
        img.verify()


def test_resize_webp(tmp_path):
    input = tmp_path / "anim.webp"
    output = tmp_path / "animation.webp"
    dummy_animation(input)

    mr.resize_webp_avif_gif_pillow(filepath_in=input, filepath_out=output, scaled_min_length=100)

    with Image.open(output) as img:
        img.verify()


def test_resize_avif(tmp_path):
    input = tmp_path / "anim.avif"
    output = tmp_path / "animation.avif"
    dummy_animation(input)

    mr.resize_webp_avif_gif_pillow(filepath_in=input, filepath_out=output, scaled_min_length=100)

    with Image.open(output) as img:
        img.verify()


def test_resize_mp4(tmp_path):
    input = ASSETS_PATH / "video.mp4"
    output = tmp_path / "video.mp4"

    mr.resize_mp4(filepath_in=input, filepath_out=output, scaled_min_length=100)

    assert output.is_file()


@pytest.mark.parametrize("suffix", [".gif", ".webp", ".avif"])
@pytest.mark.parametrize("length", [600, 1200])  # fits exactly, fits easily
def test_animation_that_fits_is_copied(tmp_path, suffix, length):
    input = tmp_path / f"anim{suffix}"
    output = tmp_path / f"resized{suffix}"
    dummy_animation(input, size=(600, 400))

    mr.resize(input, output, length)

    assert output.read_bytes() == input.read_bytes()


def test_video_that_fits_is_copied(tmp_path):
    input = ASSETS_PATH / "video.mp4"
    output = tmp_path / "video.mp4"
    with av.open(input) as container:
        video = container.streams.video[0].codec_context
        longest_side = max(video.width, video.height)

    mr.resize(input, output, longest_side)

    assert output.read_bytes() == input.read_bytes()


def test_encoded_mp4_starts_with_its_index(tmp_path):
    # such a video is copied if it fits, so it has to be playable while loading as it is
    output = tmp_path / "wigglegram.mp4"

    encode([Image.new("RGB", (64, 64), color) for color in ("red", "green")], output, durations=100)

    data = output.read_bytes()
    assert data.index(b"moov") < data.index(b"mdat")


def test_generate_resized():

    with patch.object(mr, "resize_jpeg") as mock:
        mr.resize(filepath_in=Path("somefile.jpg"), filepath_out=Path("dontcare"), scaled_min_length=100)
        mock.assert_called_once()

    with patch.object(mr, "resize_jpeg") as mock:
        mr.resize(filepath_in=Path("somefile.jpeg"), filepath_out=Path("dontcare"), scaled_min_length=100)
        mock.assert_called_once()

    with patch.object(mr, "resize_gif_pyav") as mock:
        mr.resize(filepath_in=Path("somefile.gif"), filepath_out=Path("dontcare"), scaled_min_length=100)
        mock.assert_called_once()

    with patch.object(mr, "resize_webp_avif_gif_pillow") as mock:
        mr.resize(filepath_in=Path("somefile.webp"), filepath_out=Path("dontcare"), scaled_min_length=100)
        mock.assert_called_once()

    with patch.object(mr, "resize_webp_avif_gif_pillow") as mock:
        mr.resize(filepath_in=Path("somefile.avif"), filepath_out=Path("dontcare"), scaled_min_length=100)
        mock.assert_called_once()

    with patch.object(mr, "resize_mp4") as mock:
        mr.resize(filepath_in=Path("somefile.mp4"), filepath_out=Path("dontcare"), scaled_min_length=100)
        mock.assert_called_once()


def test_generate_resized_raise_nonavail_format():
    with pytest.raises(RuntimeError):
        mr.resize(filepath_in=Path("somefile.unknownextension"), filepath_out=Path("dontcare"), scaled_min_length=100)


def test_exif_transpose():
    dim = (100, 50)
    orientation = 5  # 5==90° transpose
    jpeg_bytes_io = get_jpeg(dim)

    updated_jpeg_bytes_io = get_exiforiented_jpeg(jpeg_bytes_io, orientation)

    # orientation 5 check
    img = Image.open(jpeg_bytes_io)
    assert img.size == dim  # no orientation flag here, so same as input.
    updated_img = Image.open(updated_jpeg_bytes_io)
    assert updated_img.size == dim  # dim is not reversed because exif_transpose was not applied

    img_transposed = ImageOps.exif_transpose(Image.open(jpeg_bytes_io))
    assert img_transposed is not None
    assert img_transposed.size == dim  # no orientation flag here, so same as input.
    update_img_transpose = ImageOps.exif_transpose(Image.open(updated_jpeg_bytes_io))
    assert update_img_transpose
    assert update_img_transpose.size == dim[::-1]  # dim reversed because orientation 5=90°


@pytest.mark.parametrize("suffix", [".jpg", ".jpeg", ".webp", ".avif"])
def test_image_quality(tmp_path, suffix):
    image = Image.effect_noise((320, 240), 80).convert("RGB")
    source = tmp_path / f"full{suffix}"
    output = tmp_path / f"preview{suffix}"
    encode([image], source, quality=30)
    low_size = source.stat().st_size
    encode([image], source, quality=95)
    assert source.stat().st_size > low_size

    for method in ("bilinear", "lanczos"):
        mr.resize(source, output, 160, resampling=method, quality=30)
        low_size = output.stat().st_size
        mr.resize(source, output, 160, resampling=method, quality=95)
        assert output.stat().st_size > low_size


@pytest.mark.parametrize("suffix", [".webp", ".avif"])
def test_animation_resampling(tmp_path, suffix):
    source = tmp_path / f"full{suffix}"
    output = tmp_path / f"preview{suffix}"
    frames = [Image.new("RGB", (320, 240), color) for color in ("red", "blue")]
    encode(frames, source, durations=[100, 200], quality=92)
    with patch.object(Image.Image, "thumbnail", autospec=True, side_effect=Image.Image.thumbnail) as thumbnail:
        mr.resize(source, output, 160, resampling="lanczos", quality=70)
        assert thumbnail.call_count == 2
        assert thumbnail.call_args.args[-1] == Image.Resampling.LANCZOS
    with Image.open(output) as result:
        assert result.size == (160, 120)
        durations = []
        for frame in ImageSequence.Iterator(result):
            frame.load()
            durations.append(frame.info["duration"])
        assert durations == [100, 200]
