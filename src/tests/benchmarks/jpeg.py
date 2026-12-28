import io

import cv2
import numpy as np
from PIL import Image, JpegImagePlugin
from simplejpeg import decode_jpeg, decode_jpeg_header, encode_jpeg

QUALITY = 85


def cv2_encode(bgr):
    ok, encoded = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, QUALITY])
    if not ok:
        raise ValueError("JPEG encoding failed")
    return encoded.tobytes()


def pillow_encode(image):
    output = io.BytesIO()
    image.save(output, "JPEG", quality=QUALITY, subsampling=2)
    return output.getvalue()


def simplejpeg_encode(bgr):
    return encode_jpeg(bgr, quality=QUALITY, colorspace="BGR", colorsubsampling="420", fastdct=True)


def check_jpeg(data, size, *, reencoded=True):
    with Image.open(io.BytesIO(data)) as img:
        assert isinstance(img, JpegImagePlugin.JpegImageFile)
        assert img.size == size and img.mode == "RGB"
        if reencoded:
            assert JpegImagePlugin.get_sampling(img) == 2
        return np.asarray(img)


def pillow_scale(data):
    with Image.open(io.BytesIO(data)) as img:
        return pillow_encode(img.resize((img.width // 2, img.height // 2), Image.Resampling.BILINEAR))


def pillow_draft_scale(data):
    with Image.open(io.BytesIO(data)) as img:
        img.draft(None, (img.width // 2, img.height // 2))  # libjpeg decodes at half size, nothing left to resize
        return pillow_encode(img)


def cv2_scale(data):
    bgr = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    assert bgr is not None
    return cv2_encode(cv2.resize(bgr, None, fx=0.5, fy=0.5, interpolation=cv2.INTER_LINEAR))


def simplejpeg_scale(data):
    height, width, *_ = decode_jpeg_header(data)
    return simplejpeg_encode(decode_jpeg(data, colorspace="BGR", min_height=height // 2, min_width=width // 2))
