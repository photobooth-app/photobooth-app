import base64
import io
from abc import ABC, abstractmethod
from collections.abc import Sequence

import numpy as np
import requests
import simplejpeg
from PIL import Image

from ..models import ProviderModel


class ProviderError(RuntimeError):
    pass


def encode_jpeg(image: Image.Image, quality: int = 90) -> bytes:
    jpeg_image = image if image.mode in ("RGB", "RGBA") else image.convert("RGB")
    return simplejpeg.encode_jpeg(np.asarray(jpeg_image), quality=quality, colorspace=jpeg_image.mode, colorsubsampling="420", fastdct=True)


def to_data_uri(jpeg: bytes) -> str:
    return f"data:image/jpeg;base64,{base64.b64encode(jpeg).decode('ascii')}"


def image_input(jpeg: bytes, references: Sequence[bytes], provider_model: ProviderModel, model_name: str) -> str | list[str]:
    """value of the input image parameter of cloud providers. Reference images can only be sent to models accepting a list of images."""
    if provider_model.image_param_as_list:
        return [to_data_uri(image) for image in (jpeg, *references)]

    if references:
        raise ProviderError(
            f"the style has reference images, but the model {model_name} does not support them. Select a model that does, like Nano Banana."
        )

    return to_data_uri(jpeg)


def load_image_from_uri(uri: str, timeout: float, session: requests.Session | None = None) -> Image.Image:
    if uri.startswith("data:"):
        _, encoded = uri.split(",", 1)
        data = base64.b64decode(encoded)
    else:
        r = (session or requests).get(uri, timeout=timeout)
        r.raise_for_status()
        data = r.content

    image = Image.open(io.BytesIO(data))
    image.load()
    return image


class BaseProvider(ABC):
    @property
    @abstractmethod
    def cache_identifier(self) -> str:
        """identifies provider and model so cached results of different models are not mixed up"""

    @abstractmethod
    def restyle(self, jpeg: bytes, prompt: str, negative_prompt: str, references: Sequence[bytes] = ()) -> Image.Image:
        """send the already encoded JPEG and optional JPEG encoded style reference images to the provider and return the restyled image"""
