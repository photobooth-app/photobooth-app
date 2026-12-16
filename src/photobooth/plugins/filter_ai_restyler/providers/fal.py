from collections.abc import Sequence

import requests
from PIL import Image

from ..config import FalProviderConfig
from ..models import AiModel, ProviderModel
from .base import BaseProvider, ProviderError, image_input, load_image_from_uri


class FalProvider(BaseProvider):
    def __init__(self, config: FalProviderConfig, model: AiModel):
        if not config.api_key.get_secret_value():
            raise ProviderError("fal.ai API key is missing")

        if model.fal is None:
            raise ProviderError(f"the model {model.name} is not available on fal.ai, select another model")

        self._config = config
        self._model = model
        self._provider_model: ProviderModel = model.fal

    @property
    def cache_identifier(self) -> str:
        return f"fal:{self._provider_model.model_id}"

    def restyle(self, jpeg: bytes, prompt: str, negative_prompt: str, references: Sequence[bytes] = ()) -> Image.Image:
        cfg = self._config
        model = self._provider_model
        payload = {
            **model.extra_params,
            "prompt": prompt,
            model.image_param_name: image_input(jpeg, references, model, self._model.name),
            "num_images": 1,
            "sync_mode": True,
        }

        r = requests.post(
            f"{str(cfg.base_url).rstrip('/')}/{model.model_id}",
            json=payload,
            headers={"Authorization": f"Key {cfg.api_key.get_secret_value()}"},
            timeout=cfg.timeout,
        )
        if not r.ok:
            raise ProviderError(f"fal.ai request failed with status {r.status_code}: {r.text[:300]}")

        result = r.json()
        if any(result.get("has_nsfw_concepts") or []):
            raise ProviderError("fal.ai flagged the result as NSFW")

        try:
            url = result["images"][0]["url"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError(f"unexpected fal.ai response: {str(result)[:300]}") from exc

        return load_image_from_uri(url, cfg.timeout)
