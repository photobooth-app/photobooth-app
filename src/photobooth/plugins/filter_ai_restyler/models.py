"""Models the AI restyler can use. They are predefined and not configurable, the user only selects one of them.

A model is independent of the provider: it defines the prompt additions that work well with it and how each cloud provider
addresses it. ComfyUI runs whatever its workflow defines, so only the prompt additions of the selected model apply there.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

ModelId = Literal["flux-kontext-pro", "nano-banana"]

_PRESERVE_PEOPLE = (
    "Preserve each person's facial features, face shape, eyes, nose, jawline, hairstyle, facial hair, skin tone, age and gender presentation "
    "so they stay clearly recognizable.",
    "Keep the number of people and their expressions unchanged.",
)


@dataclass(frozen=True)
class ProviderModel:
    """how a cloud provider addresses the model"""

    model_id: str
    image_param_name: str
    image_param_as_list: bool = False
    extra_params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AiModel:
    id: ModelId
    name: str
    replicate: ProviderModel
    fal: ProviderModel
    prompt_prefixes: tuple[str, ...] = ()
    prompt_suffixes: tuple[str, ...] = _PRESERVE_PEOPLE
    reference_prompt: str = ""

    @property
    def supports_reference_images(self) -> bool:
        return self.replicate.image_param_as_list and self.fal.image_param_as_list


MODELS: dict[ModelId, AiModel] = {
    "flux-kontext-pro": AiModel(
        id="flux-kontext-pro",
        name="FLUX.1 Kontext Pro",
        replicate=ProviderModel(
            model_id="black-forest-labs/flux-kontext-pro",
            image_param_name="input_image",
            extra_params={"aspect_ratio": "match_input_image", "output_format": "jpg"},
        ),
        fal=ProviderModel(model_id="fal-ai/flux-pro/kontext", image_param_name="image_url"),
    ),
    "nano-banana": AiModel(
        id="nano-banana",
        name="Nano Banana",
        replicate=ProviderModel(
            model_id="google/nano-banana",
            image_param_name="image_input",
            image_param_as_list=True,
            extra_params={"aspect_ratio": "match_input_image", "output_format": "jpg"},
        ),
        fal=ProviderModel(model_id="fal-ai/nano-banana/edit", image_param_name="image_urls", image_param_as_list=True),
        reference_prompt=(
            "The first image is the photo to transform. The other images are style references only: match their artistic style, colors "
            "and rendering, but do not copy their people, objects or composition."
        ),
    ),
}
