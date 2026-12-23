from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, NonNegativeInt, PositiveInt, StringConstraints, Tag
from pydantic_extra_types.color import Color

from ...mediaprocessing.steps.image import PluginFilters, get_plugin_avail_filters
from ..file_suggestions import OptionalFontFile, OptionalImageFile
from ..serializer import HexColor


def _filter_options(schema: dict[str, Any]) -> None:
    # Offer only active filters, but preserve saved AI style IDs across plugin changes.
    schema["ui_schema_extra"] = {"filter_options": [key for key, _ in get_plugin_avail_filters()]}


AiFilterId = Annotated[str, StringConstraints(pattern=r"^FilterAiRestyler\.[a-z0-9_-]+$")]
ImageFilter = Annotated[PluginFilters | AiFilterId, Field(json_schema_extra=_filter_options)]


class TextElementConfig(BaseModel):
    model_config = ConfigDict(title="Text")

    type: Literal["text"] = "text"
    text: str = Field(
        default="",
        description="Text to render. Use {date} and {time} for dynamic content.",
    )
    pos_x: NonNegativeInt = Field(
        default=50,
        description="Position of the text's left edge in reference to the left edge of the canvas.",
    )
    pos_y: NonNegativeInt = Field(
        default=50,
        description="Position of the text's top edge in reference to the top edge of the canvas.",
    )
    rotate: int = Field(
        default=0,
        description="Rotate the text around its own center. Positive numbers rotate counterclockwise, negative clockwise.",
    )
    font_size: PositiveInt = 40
    font: OptionalFontFile = Path("userdata/demoassets/fonts/Roboto-Bold.ttf")
    color: HexColor = Color("#cd1c18")


class ImageElementConfig(BaseModel):
    model_config = ConfigDict(title="Image")

    type: Literal["image"] = "image"
    image: OptionalImageFile = Field(
        default=None,
        description="Image to place, for example a logo or watermark. Transparent PNGs are supported. The file must be in the userdata folder of the working directory.",
    )
    pos_x: NonNegativeInt = Field(
        default=50,
        description="Position of the element's left edge in reference to the left edge of the canvas.",
    )
    pos_y: NonNegativeInt = Field(
        default=50,
        description="Position of the element's top edge in reference to the top edge of the canvas.",
    )
    width: PositiveInt = Field(
        default=200,
        description="Width of the element. The image is fit into width/height keeping its aspect ratio.",
    )
    height: PositiveInt = Field(
        default=200,
        description="Height of the element. The image is fit into width/height keeping its aspect ratio.",
    )
    rotate: int = Field(
        default=0,
        description="Rotate the image around its own center. Positive numbers rotate counterclockwise, negative clockwise.",
    )
    opacity: float = Field(
        default=1.0,
        ge=0.0,
        le=1.0,
        description="Opacity of the image, 0 is fully transparent, 1 is fully opaque.",
    )


def _canvas_element_type(v: Any) -> str:
    # entries without type are legacy texts
    if isinstance(v, dict):
        return v.get("type", "text")
    return getattr(v, "type", "text")


CanvasElement = Annotated[
    Annotated[TextElementConfig, Tag("text")] | Annotated[ImageElementConfig, Tag("image")],
    Discriminator(_canvas_element_type),
]


class CollageMergeDefinition(BaseModel):
    model_config = ConfigDict(title="Collage Image")

    description: str = Field(
        default="",
        description="A description just for you.",
    )
    pos_x: NonNegativeInt = Field(
        default=50,
        description="Position of the image's left edge in reference to the left edge of the canvas.",
    )
    pos_y: NonNegativeInt = Field(
        default=50,
        description="Position of the image's top edge in reference to the top edge of the canvas.",
    )
    pos_z: NonNegativeInt = Field(
        default=0,
        description="Layer of the image. Higher layers are drawn on top of lower ones. For equal numbers, the capture order decides.",
    )
    width: PositiveInt = Field(
        default=600,
        description="Width of the area the image fills on the canvas. If the aspect ratios differ, the image is scaled to cover the whole area and the excess is cropped.",
    )
    height: PositiveInt = Field(
        default=600,
        description="Height of the area the image fills on the canvas. If the aspect ratios differ, the image is scaled to cover the whole area and the excess is cropped.",
    )
    rotate: int = Field(
        default=0,
        description="Rotate the image before merging. Positive numbers rotate counterclockwise, negative clockwise.",
    )
    predefined_image: OptionalImageFile = Field(
        default=None,
        description="Use a predefined image instead of a capture from camera for static content.",
    )
    image_filter: ImageFilter = Field(
        default=PluginFilters("original"),
    )


class AnimationMergeDefinition(BaseModel):
    model_config = ConfigDict(title="Animation Frame")

    duration: PositiveInt = 2000
    predefined_image: OptionalImageFile = Field(
        default=None,
    )
    image_filter: ImageFilter = Field(
        default=PluginFilters("original"),
    )
