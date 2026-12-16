import logging
import time
import uuid
from collections.abc import Sequence

import requests
import simplejpeg
from PIL import Image

from ..config import RunwareProviderConfig
from ..models import AiModel, ProviderModel
from .base import BaseProvider, ProviderError, image_input, load_image_from_uri

logger = logging.getLogger(__name__)

POLL_INTERVAL = 1.0


def closest_size(width: int, height: int, sizes: Sequence[tuple[int, int]]) -> tuple[int, int]:
    """the size with the aspect ratio closest to width/height"""
    return min(sizes, key=lambda size: abs(size[0] / size[1] - width / height))


class RunwareProvider(BaseProvider):
    def __init__(self, config: RunwareProviderConfig, model: AiModel):
        if not config.api_key.get_secret_value():
            raise ProviderError("Runware API key is missing")

        if model.runware is None:
            raise ProviderError(f"the model {model.name} is not available on Runware, select another model")

        self._config = config
        self._model = model
        self._provider_model: ProviderModel = model.runware
        self._session = requests.Session()
        self._session.headers["Authorization"] = f"Bearer {config.api_key.get_secret_value()}"

    @property
    def cache_identifier(self) -> str:
        return f"runware:{self._provider_model.model_id}"

    def restyle(self, jpeg: bytes, prompt: str, negative_prompt: str, references: Sequence[bytes] = ()) -> Image.Image:
        cfg = self._config
        model = self._provider_model
        deadline = time.monotonic() + cfg.timeout
        task_uuid = str(uuid.uuid4())

        images = image_input(jpeg, references, model, self._model.name)
        task: dict = {
            **model.extra_params,
            "taskType": "imageInference",
            "taskUUID": task_uuid,
            "model": model.model_id,
            "positivePrompt": prompt,
            "inputs": {model.image_param_name: images if isinstance(images, list) else [images]},
            "numberResults": 1,
            "outputType": "URL",
            "outputFormat": "JPG",
            "deliveryMethod": "sync",
            "includeCost": True,
        }
        if model.output_sizes:
            height, width, _, _ = simplejpeg.decode_jpeg_header(jpeg)
            task["width"], task["height"] = closest_size(width, height, model.output_sizes)

        # the sync request waits for the result, but returns with status processing if the task takes too long.
        result = self._request(task, task_uuid)
        while result.get("status") == "processing":
            if time.monotonic() > deadline:
                raise ProviderError(f"Runware task did not finish within {cfg.timeout}s")

            time.sleep(POLL_INTERVAL)
            result = self._request({"taskType": "getResponse", "taskUUID": task_uuid}, task_uuid)

        if result.get("NSFWContent"):
            raise ProviderError("Runware flagged the result as NSFW")

        url = result.get("imageURL")
        if not isinstance(url, str):
            raise ProviderError(f"unexpected Runware response: {str(result)[:300]}")

        if "cost" in result:
            logger.info(f"Runware task cost {result['cost']}")

        # no session: the API key must not be sent to the image host.
        return load_image_from_uri(url, cfg.timeout)

    def _request(self, task: dict, task_uuid: str) -> dict:
        r = self._session.post(str(self._config.base_url), json=[task], timeout=self._config.timeout)

        try:
            response = r.json()
        except ValueError as exc:
            raise ProviderError(f"Runware request failed with status {r.status_code}: {r.text[:300]}") from exc

        errors = response.get("errors") if isinstance(response, dict) else None
        if errors:
            messages = "; ".join(f"{error.get('code')}: {error.get('message')}" for error in errors)
            raise ProviderError(f"Runware request failed with status {r.status_code}: {messages[:300]}")
        if not r.ok:
            raise ProviderError(f"Runware request failed with status {r.status_code}: {r.text[:300]}")

        for result in response.get("data") or []:
            if result.get("taskUUID") == task_uuid:
                return result

        raise ProviderError(f"unexpected Runware response: {str(response)[:300]}")
