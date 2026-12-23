from collections.abc import Iterator
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    FilePath,
    HttpUrl,
    NonNegativeInt,
    PositiveFloat,
    PositiveInt,
    SecretStr,
    SerializationInfo,
    field_serializer,
    field_validator,
)
from pydantic_settings import SettingsConfigDict

from ... import CONFIG_PATH
from ...services.config import messages
from ...services.config.baseconfig import BaseConfig, SaveIssue
from ...services.config.enabled_if import enabled_if
from ...services.config.file_suggestions import ImageFile, OptionalImageFile
from ...services.config.serializer import contextual_serializer_password
from ...services.config.ui_labels import ui_labels
from .models import ModelId

MAX_REFERENCE_IMAGES = 3
REFERENCE_IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp")


class AiStyle(BaseModel):
    model_config = ConfigDict(title="AI Style")

    id: str = Field(
        title="ID",
        pattern=r"^[a-z0-9_-]+$",
        description="Unique identifier of the style (lowercase letters, numbers, '-' and '_' only). Used to reference the filter in actions.",
    )
    name: str = Field(description="Display name of the style.")
    prompt: str = Field(description="Complete prompt of the style sent to the model.")
    reference_images: list[ImageFile] = Field(
        default=[],
        max_length=MAX_REFERENCE_IMAGES,
        description=f"Optional style reference images (up to {MAX_REFERENCE_IMAGES}, jpg, png or webp) sent along with the photo, "
        "so the model can copy their look. On Replicate, fal.ai and Runware this needs a model that supports reference images (Nano Banana, FLUX.2 [klein] 9B KV). "
        "ComfyUI workflows receive them at the placeholders {{reference_1}} to {{reference_3}}.",
    )
    negative_prompt: str = Field(
        default="", description="Optional negative prompt. Only used by ComfyUI workflows with a {{negative_prompt}} placeholder."
    )
    userselectable: bool = Field(title="Offer to Users", default=True, description="Users can choose this style in the gallery.")
    preview_image: OptionalImageFile = Field(
        default=None,
        description="Optional sample image shown as the preview in the filter selection. The image is center-cropped to the photo's aspect ratio without resizing. If empty, the preview shipped with the plugin for this style id is used. No AI request is made for previews.",
    )

    @field_validator("reference_images")
    @classmethod
    def reference_image_types(cls, images: list[FilePath]) -> list[FilePath]:
        for image in images:
            if image.suffix.lower() not in REFERENCE_IMAGE_SUFFIXES:
                raise ValueError(f"reference image {image} is not supported, use one of {', '.join(REFERENCE_IMAGE_SUFFIXES)}")
        return images


class _ApiKeyProviderConfig(BaseModel):
    api_key: SecretStr = Field(title="API Key", default=SecretStr(""), description="API key of the provider.")
    timeout: PositiveFloat = Field(default=30.0, description="Maximum time in seconds to wait for a result.")

    @field_serializer("api_key")
    def contextual_serializer(self, value, info: SerializationInfo):
        return contextual_serializer_password(value, info)


class ReplicateProviderConfig(_ApiKeyProviderConfig):
    model_config = ConfigDict(title="Replicate")
    provider_type: Literal["replicate"] = "replicate"

    base_url: HttpUrl = Field(title="Base URL", default=HttpUrl("https://api.replicate.com/v1"), description="Replicate API endpoint.")


class FalProviderConfig(_ApiKeyProviderConfig):
    model_config = ConfigDict(title="fal.ai")
    provider_type: Literal["fal"] = "fal"

    base_url: HttpUrl = Field(title="Base URL", default=HttpUrl("https://fal.run"), description="fal.ai synchronous API endpoint.")


class RunwareProviderConfig(_ApiKeyProviderConfig):
    model_config = ConfigDict(title="Runware")
    provider_type: Literal["runware"] = "runware"

    base_url: HttpUrl = Field(title="Base URL", default=HttpUrl("https://api.runware.ai/v1"), description="Runware API endpoint.")


class ComfyUIProviderConfig(BaseModel):
    model_config = ConfigDict(title="ComfyUI (local)")
    provider_type: Literal["comfyui"] = "comfyui"

    base_url: HttpUrl = Field(title="Base URL", default=HttpUrl("http://127.0.0.1:8188"), description="URL of the ComfyUI server.")
    api_key: SecretStr = Field(
        title="API Key", default=SecretStr(""), description="Optional bearer token if ComfyUI is behind an authenticating proxy."
    )
    workflow_file: FilePath | None = Field(
        default=None,
        description="Workflow exported from ComfyUI in API format. The workflow defines which model runs; the model selected here only changes the prompt additions. Use the placeholders {{image}}, {{prompt}}, {{negative_prompt}} and {{seed}}. Style reference images are available at {{reference_1}} to {{reference_3}}.",
        json_schema_extra={"list_api": "/api/admin/enumerate/userfiles"},
    )
    timeout: PositiveFloat = Field(default=60.0, description="Maximum time in seconds to wait for a result.")

    @field_serializer("api_key")
    def contextual_serializer(self, value, info: SerializationInfo):
        return contextual_serializer_password(value, info)


ProviderConfig = ReplicateProviderConfig | FalProviderConfig | RunwareProviderConfig | ComfyUIProviderConfig


# shared sentences of the default prompts. Every style prompt is complete on its own, so each style can be tuned independently.
_KEEP_COMPOSITION = "Keep every person in the exact same position, scale and pose, with identical camera angle, framing and perspective."
_RESTYLE_ONLY = "Only change the artistic rendering, clothing and background to match the style."

DEFAULT_STYLES = [
    AiStyle(
        id="vintage-1920s",
        name="1920s",
        prompt=(
            "Turn this photo into a black-and-white 1920s photograph with period-appropriate clothing and surroundings, soft film grain "
            f"and a gentle vignette, while preserving each person's face, hairstyle, facial hair, age and gender presentation. {_KEEP_COMPOSITION}"
        ),
    ),
    AiStyle(
        id="disposable-1996",
        name="1996 Disposable Camera",
        prompt=(
            "Turn this photo into an authentic mid-1990s disposable camera snapshot. Keep every person's face, expression, hairstyle and pose "
            "identical, and keep the framing, camera angle and subject placement unchanged. "
            "Dress everyone in typical mid-1990s fashion such as oversized graphic T-shirts, color-blocked windbreakers, flannel shirts, "
            "baggy jeans or denim jackets. Use the harsh direct flash of a point-and-shoot camera, visible 35mm film grain, slight plastic-lens "
            "softness and chromatic aberration, warm skin tones and slightly washed-out shadows. "
            'Add a glowing orange retro LED date stamp reading "08 10 \'96" in the bottom-right corner.'
        ),
    ),
    AiStyle(
        id="pixar-3d",
        name="3D Animation",
        prompt=(
            "Convert this photo into a scene from a 3D animated movie, with every person rendered as a stylized 3D animated character "
            f"with smooth shading, expressive eyes and soft lighting. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="pixel-rpg",
        name="8-bit RPG",
        prompt=(
            "Redraw everyone in this photo as a party of characters in an 8-bit role-playing video game, seen from a slightly elevated "
            "top-down view. Use a limited retro color palette, crisp square pixels and simple pixel-art backgrounds. Keep each person "
            "recognizable through their hairstyle, hair color, skin tone, glasses and clothing colors. Do not add names or text."
        ),
    ),
    AiStyle(
        id="gekiga",
        name="80s Action Manga",
        prompt=(
            "Redraw this photo as a hyper-detailed 1980s action manga illustration with heavy black ink cross-hatching, dramatic "
            "high-contrast shadows, cinematic wasteland lighting and a subtle film grain texture. Make the poses slightly more heroic, "
            "but keep every person in the same position, with the same camera angle and framing."
        ),
    ),
    AiStyle(
        id="anime",
        name="Anime",
        prompt=(
            "Redraw this photo as a Japanese anime illustration with clean line art, large expressive eyes, flat cel shading and vibrant colors. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="astronaut",
        name="Astronaut",
        prompt=(
            "Turn this photo into a realistic photo of astronauts. Dress everyone in detailed spacesuits with open or clear visors, so their "
            f"faces stay clearly visible. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="lego",
        name="Brick Figures",
        prompt=(
            "Rebuild this photo as a scene made of toy plastic bricks, with every person turned into a toy brick minifigure that keeps their "
            f"hairstyle, hair color, facial hair, glasses and clothing colors. {_KEEP_COMPOSITION}"
        ),
    ),
    AiStyle(
        id="cartoon",
        name="Cartoon",
        prompt=f"Redraw this photo as a colorful 2D cartoon illustration with bold outlines and flat colors. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
    AiStyle(
        id="chibi",
        name="Chibi",
        prompt=(
            "Transform every person in this photo into a cute super-deformed chibi character with an oversized head, small body and "
            "big expressive eyes, drawn as a clean, colorful anime-style illustration. Keep each person's hairstyle, hair color, "
            "skin tone, glasses and clothing colors recognizable, and keep their poses and positions. Always show the full "
            "body of every character, even if it is cut off in the photo."
        ),
    ),
    AiStyle(
        id="clay",
        name="Clay Figure",
        prompt=(
            "Turn this photo into a still from a stop-motion clay animation, with handcrafted plasticine figures and textured surfaces. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="comic",
        name="Comic Book",
        prompt=f"Redraw this photo as a comic book panel with bold ink lines and halftone shading. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
    AiStyle(
        id="cyberpunk",
        name="Cyberpunk",
        prompt=f"Turn this photo into a cyberpunk scene with neon lights and futuristic clothing. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
    AiStyle(
        id="elven-fantasy",
        name="Elven Fantasy",
        prompt=(
            "Turn this photo into a photorealistic high-fantasy film still. Dress everyone in elegant elven clothing and give them subtly "
            "pointed elven ears. Use soft, ethereal low-contrast lighting, shimmering highlights and a cinematic film grain and color palette. "
            f"{_KEEP_COMPOSITION}"
        ),
    ),
    AiStyle(
        id="fashion-doll",
        name="Fashion Doll",
        prompt=(
            "Turn everyone in this photo into glossy plastic fashion dolls with molded hair and fashionable outfits, in vibrant "
            f"pink-accented colors in front of a playful toy-box backdrop. {_KEEP_COMPOSITION}"
        ),
    ),
    AiStyle(
        id="impasto",
        name="Impasto Painting",
        prompt=f"Repaint this photo as an oil painting with thick, textured brushstrokes. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
    AiStyle(
        id="impressionist",
        name="Impressionist Painting",
        prompt=(
            "Repaint this photo as an impressionist oil painting with visible short brushstrokes, soft natural light and vibrant colors "
            f"that capture the atmosphere rather than fine detail. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="kaleidoscope",
        name="Kaleidoscope",
        prompt=(
            "Turn this photo into a symmetrical kaleidoscope artwork with repeating geometric mirror patterns and vivid colors. "
            "Keep the people in the center of the image with their faces fully recognizable."
        ),
    ),
    AiStyle(
        id="kids",
        name="Kids' Illustration",
        prompt=(
            "Redraw this photo as a whimsical children's storybook illustration with soft pastels and hand-drawn details, keeping people "
            f"their original ages. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="marble",
        name="Marble Sculpture",
        prompt=(
            "Turn this photo into a white Carrara marble sculpture with finely chiseled details, natural stone veins and soft museum lighting. "
            f"{_KEEP_COMPOSITION}"
        ),
    ),
    AiStyle(
        id="medieval",
        name="Medieval",
        prompt=(
            f"Repaint this photo as a medieval painting, with people dressed in medieval clothing in a castle setting. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="mountain",
        name="Mountain Adventure",
        prompt=(
            "Turn this photo into a realistic outdoor adventure photo. Dress everyone in technical hiking gear with backpacks and replace the "
            f"background with a scenic alpine mountain landscape on a clear day. {_KEEP_COMPOSITION}"
        ),
    ),
    AiStyle(
        id="neotokyo",
        name="Neo Tokyo",
        prompt=(
            "Redraw this photo as a 1990s hand-drawn cyberpunk anime scene with cel shading and neon-lit Japanese city details. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="pencil-sketch",
        name="Pencil Sketch",
        prompt=(
            "Redraw this photo as a detailed graphite pencil sketch with fine cross-hatching and soft shading on white paper. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="pop-art",
        name="Pop Art",
        prompt=f"Turn this photo into a pop art print with bright flat colors and ben-day dots. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
    AiStyle(
        id="renaissance",
        name="Renaissance",
        prompt=f"Repaint this photo as a renaissance oil painting with dramatic chiaroscuro lighting. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
    AiStyle(
        id="retro",
        name="Retro Illustration",
        prompt=(
            "Redraw this photo as a mid-century retro illustration with flat pastel colors, geometric shapes and vintage print texture. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="scifi",
        name="Sci-Fi",
        prompt=(
            "Turn this photo into a bright science-fiction film scene with clean futuristic architecture, metallic details and cool lighting. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="superhero",
        name="Superhero",
        prompt=(
            "Turn this photo into a cinematic superhero scene with colorful heroic costumes and capes, keeping each person's face uncovered "
            f"and recognizable. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="vaporwave",
        name="Vaporwave",
        prompt=(
            "Redraw this photo as a vaporwave illustration with pastel pink and turquoise colors and retro digital textures. "
            f"{_KEEP_COMPOSITION} {_RESTYLE_ONLY}"
        ),
    ),
    AiStyle(
        id="watercolor",
        name="Watercolor",
        prompt=f"Repaint this photo as a soft watercolor painting on textured paper. {_KEEP_COMPOSITION} {_RESTYLE_ONLY}",
    ),
]


class Common(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if("enabled"))

    enabled: bool = Field(
        default=False,
        description="Enable AI restyling. Images are sent to the selected provider. If you use a cloud provider, each processed image is billed "
        "by the provider and personal data leaves the device, so inform your guests.",
    )
    model: ModelId = Field(
        default="nano-banana",
        description="Model used to restyle images. FLUX.1 Kontext Pro is fast and preserves people well, Nano Banana also supports style reference images (on Runware, Nano Banana 2.1 is used). FLUX.2 [klein] 9B KV is only available on Runware, is very fast and low-cost, and supports style reference images. On ComfyUI the workflow defines the model, the selection only changes the prompt additions.",
    )
    max_input_size: PositiveInt = Field(
        default=1024,
        description="Images are downscaled to this length of the longest side before upload. The result is scaled back to the original size.",
    )
    max_concurrent_requests: PositiveInt = Field(default=2, description="Maximum number of requests processed at the same time.")
    cache_max_entries: NonNegativeInt = Field(
        default=200,
        description="Results are cached so reprocessing does not trigger a new paid request. Set to 0 to disable the cache.",
    )

    add_userselectable_filter: bool = Field(
        title="Offer to Users",
        default=True,
        description="Add the styles to the filters the user can choose from. Otherwise you can only set them in the actions.",
    )


class FilterAiRestylerConfig(BaseConfig):
    model_config = SettingsConfigDict(
        title="Filter Stage AI Restyler Plugin Config",
        json_file=f"{CONFIG_PATH}plugin_filter_ai_restyler.json",
        env_prefix="filter-ai-restyler-",
        json_schema_extra=ui_labels("AI Style Filter", common="Common", provider="Provider", styles="Styles"),
    )

    common: Common = Common()
    provider: ProviderConfig = Field(
        default=ReplicateProviderConfig(),
        discriminator="provider_type",
        description="Provider used to restyle images.",
    )

    styles: list[AiStyle] = Field(
        default=DEFAULT_STYLES,
        description="If you disable the plugin or remove a style, actions keep the selected style and skip it until it is available again.",
    )

    @field_validator("styles")
    @classmethod
    def unique_style_ids(cls, styles: list[AiStyle]) -> list[AiStyle]:
        ids = [style.id for style in styles]
        duplicates = sorted({_id for _id in ids if ids.count(_id) > 1})
        if duplicates:
            raise ValueError(f"style ids must be unique, duplicates: {duplicates}")
        return styles

    def save_issues(self) -> Iterator[SaveIssue]:
        if self.common.enabled and isinstance(self.provider, ComfyUIProviderConfig) and not self.provider.workflow_file:
            yield SaveIssue(("provider", "workflow_file"), messages.WORKFLOW_FILE_MISSING, (("common", "enabled"), ("provider", "provider_type")))

    def get_style(self, style_id: str) -> AiStyle:
        for style in self.styles:
            if style.id == style_id:
                return style

        raise ValueError(f"AI style '{style_id}' is not configured")
