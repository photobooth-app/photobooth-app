from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..enabled_if import enabled_if
from ..file_suggestions import OptionalImageFile


class Watermark(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if("enable"))

    enable: bool = Field(
        default=False,
        description="Apply a watermark to the final image.",
    )
    image: OptionalImageFile = Field(
        default=None,
        description="Image to overlay on the final result. Use a PNG with transparency. The file must be in the userdata folder of the working directory.",
    )
    fill_method: Literal["cover", "contain"] = Field(
        default="cover",
        description="Scale and center the watermark while preserving its aspect ratio. Cover fills the image and may crop the watermark; contain shows the entire watermark.",
    )
