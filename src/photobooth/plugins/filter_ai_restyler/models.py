"""Models the AI restyler can use. They are predefined and not configurable, the user only selects one of them.

A model is independent of the provider: it defines the prompt additions that work well with it and how each cloud provider
addresses it. Not every model is available on every cloud provider. ComfyUI runs whatever its workflow defines, so only the
prompt additions of the selected model apply there.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

ModelId = Literal["flux-kontext-pro", "nano-banana", "flux-2-klein-9b-kv"]

_PRESERVE_PEOPLE = (
    "Preserve each person's facial features, face shape, eyes, nose, jawline, hairstyle, facial hair, skin tone, age and gender presentation "
    "so they stay clearly recognizable.",
    "Keep the number of people and their expressions unchanged.",
)

_REFERENCE_PROMPT = (
    "The first image is the photo to transform. The other images are style references only: match their artistic style, colors "
    "and rendering, but do not copy their people, objects or composition."
)

# about 1 megapixel in common aspect ratios, all multiples of 16.
_FLUX_SIZES = ((1568, 672), (1392, 752), (1248, 832), (1184, 880), (1024, 1024), (880, 1184), (832, 1248), (752, 1392), (672, 1568))


@dataclass(frozen=True)
class ProviderModel:
    """how a cloud provider addresses the model"""

    model_id: str
    image_param_name: str
    image_param_as_list: bool = False
    extra_params: dict[str, Any] = field(default_factory=dict)
    output_sizes: tuple[tuple[int, int], ...] = ()
    """(width, height) pairs the model accepts. If set, the size closest to the aspect ratio of the input is requested."""


@dataclass(frozen=True)
class AiModel:
    id: ModelId
    name: str
    replicate: ProviderModel | None = None
    fal: ProviderModel | None = None
    runware: ProviderModel | None = None
    prompt_prefixes: tuple[str, ...] = ()
    prompt_suffixes: tuple[str, ...] = _PRESERVE_PEOPLE
    reference_prompt: str = ""

    @property
    def supports_reference_images(self) -> bool:
        """True if every cloud provider offering the model accepts a list of images"""
        return all(provider.image_param_as_list for provider in (self.replicate, self.fal, self.runware) if provider)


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
        runware=ProviderModel(
            model_id="bfl:3@1",
            image_param_name="referenceImages",
            # Runware requires one of the sizes FLUX.1 Kontext supports, it does not match the input aspect ratio itself.
            output_sizes=_FLUX_SIZES,
        ),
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
        # Runware does not offer the original Nano Banana, its successor 2.1 is the closest. The resolution makes the output match the
        # aspect ratio of the input image.
        runware=ProviderModel(
            model_id="google:nano-banana@2.1",
            image_param_name="referenceImages",
            image_param_as_list=True,
            extra_params={"resolution": "1K"},
        ),
        reference_prompt=_REFERENCE_PROMPT,
    ),
    "flux-2-klein-9b-kv": AiModel(
        id="flux-2-klein-9b-kv",
        name="FLUX.2 [klein] 9B KV",
        # accepts up to 4 images, which covers the photo and the maximum of 3 style references.
        runware=ProviderModel(model_id="runware:400@6", image_param_name="referenceImages", image_param_as_list=True, output_sizes=_FLUX_SIZES),
        reference_prompt=_REFERENCE_PROMPT,
    ),
}
