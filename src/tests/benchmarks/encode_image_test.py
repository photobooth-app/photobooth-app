import io
from functools import partial
from pathlib import Path

import cv2
import numpy as np
import pytest
import simplejpeg
from PIL import Image
from turbojpeg import TJFLAG_ACCURATEDCT, TJFLAG_FASTDCT, TJSAMP_420

from .jpeg import QUALITY, check_jpeg, cv2_encode, pillow_encode, simplejpeg_encode, turbojpeg, turbojpeg_encode


def turbojpeg_inplace_encode(frame, buffer):
    result, length = turbojpeg.encode(frame, quality=QUALITY, jpeg_subsample=TJSAMP_420, flags=TJFLAG_ACCURATEDCT, dst=buffer)
    if result is not buffer:
        raise ValueError("TurboJPEG did not reuse the destination buffer")
    return bytes(memoryview(buffer)[:length])


def pillow_encode_bgr(frame, fmt, **options):
    image = Image.frombytes("RGB", frame.shape[1::-1], memoryview(frame), "raw", "BGR")
    if fmt == "JPEG":
        return pillow_encode(image)
    output = io.BytesIO()
    image.save(output, fmt, **options)
    return output.getvalue()


def cv2_encode_bgr(frame, ext, params):
    ok, data = cv2.imencode(ext, frame, params)
    if not ok:
        raise ValueError(f"Encoding {ext} failed")
    return data.tobytes()


def full_range_i420(frame):
    # OpenCV's BGR2YUV_I420 uses video range. JPEG expects full-range Y, Cb, Cr.
    height, width = frame.shape[:2]
    y, cr, cb = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2YCrCb))
    chroma = [cv2.resize(plane, (width // 2, height // 2), interpolation=cv2.INTER_AREA).reshape(-1, width) for plane in (cb, cr)]
    return np.vstack((y, *chroma))


def simplejpeg_yuv420_encode(frame, height, width):
    u, v = frame[height:].reshape(2, height // 2, width // 2)
    return simplejpeg.encode_jpeg_yuv_planes(frame[:height], u, v, quality=QUALITY, fastdct=True)


def cases():
    # Include conversion from the camera format and return owned bytes in every case.
    encoders = {
        "jpeg": {
            "turbojpeg": turbojpeg_encode,
            "turbojpeg_inplace": turbojpeg_inplace_encode,
            "opencv": cv2_encode,
            "pillow": partial(pillow_encode_bgr, fmt="JPEG"),
        },
        # SimpleJPEG does not expose TurboJPEG's explicit accurate DCT flag.
        "jpeg_fast": {
            "turbojpeg": partial(turbojpeg_encode, flags=TJFLAG_FASTDCT),
            "simplejpeg": simplejpeg_encode,
        },
        "webp": {
            "opencv": partial(cv2_encode_bgr, ext=".webp", params=[cv2.IMWRITE_WEBP_QUALITY, QUALITY]),
            "pillow": partial(pillow_encode_bgr, fmt="WEBP", quality=QUALITY, method=4),
        },
        "webp_lossless": {
            "opencv": partial(cv2_encode_bgr, ext=".webp", params=[cv2.IMWRITE_WEBP_QUALITY, 101]),
            "pillow": partial(pillow_encode_bgr, fmt="WEBP", lossless=True, quality=70, method=4),
        },
        "png": {
            "opencv": partial(cv2_encode_bgr, ext=".png", params=[cv2.IMWRITE_PNG_COMPRESSION, 1]),
            "pillow": partial(pillow_encode_bgr, fmt="PNG", compress_level=1),
        },
        "avif": {"pillow": partial(pillow_encode_bgr, fmt="AVIF", quality=QUALITY, speed=10)},
        "jpeg_i420": {
            "simplejpeg": simplejpeg_yuv420_encode,
            "turbojpeg": partial(turbojpeg.encode_from_yuv, quality=QUALITY, jpeg_subsample=TJSAMP_420, flags=TJFLAG_FASTDCT),
        },
    }
    for resolution, filename in [("hires", "input.jpg"), ("lores", "input_lores.jpg")]:
        for codec, libraries in encoders.items():
            group = f"encode_{resolution}_{codec}"
            for name, encode in libraries.items():
                yield pytest.param(filename, codec, encode, id=f"{group}-{name}", marks=pytest.mark.benchmark(group=group))


@pytest.mark.parametrize("filename,codec,encode", list(cases()))
def test_encode(benchmark, filename, codec, encode):
    frame = turbojpeg.decode((Path("src/tests/assets") / filename).read_bytes())
    height, width = frame.shape[:2]
    if codec == "jpeg_i420":
        yuv = full_range_i420(frame)
        data = benchmark(encode, yuv, height, width)
    elif encode is turbojpeg_inplace_encode:
        data = benchmark(encode, frame, bytearray(turbojpeg.buffer_size(frame, TJSAMP_420)))
    else:
        data = benchmark(encode, frame)

    benchmark.extra_info["output_bytes"] = len(data)
    if codec.startswith("jpeg"):
        rgb = check_jpeg(data, (width, height))
    else:
        with Image.open(io.BytesIO(data)) as image:
            assert image.format == codec.split("_")[0].upper()
            assert image.size == (width, height)
            rgb = np.asarray(image.convert("RGB"))
    reference = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
    if codec in ("png", "webp_lossless"):
        assert np.array_equal(rgb, reference)
    else:
        score = cv2.PSNR(reference, rgb)
        benchmark.extra_info["psnr_db"] = score
        if codec == "jpeg_i420":
            baseline = check_jpeg(cv2_encode(frame), (width, height))
            assert score >= cv2.PSNR(reference, baseline) - 2, "Check JPEG color range and chroma order"
