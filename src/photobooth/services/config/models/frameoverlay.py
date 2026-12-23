from pydantic import BaseModel, ConfigDict, Field

from ..enabled_if import enabled_if
from ..file_suggestions import OptionalImageFile


class FrameOverlay(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if("enable"))

    enable: bool = Field(
        default=False,
        description="Enable to overlay to be displayed.",
    )
    image: OptionalImageFile = Field(
        # factories are not part of json schema export. path is not json convertible so it would warn and not include the default. using factory, we skip the warning for same outcome.
        default=None,
        description="This image frame is overlayed on the camera images. This image determines the output image size and aspect ratio during image processing. Photos are visible through transparent parts, so the overlay should be in PNG format usually.",
    )
    mirror_effect: bool = Field(
        default=False,
        description="Flip the overlay image horizontally. This can be when the livestream is also flipped (mirror-effect on) as it helps users to gather and align in the scene. Text in the overlay appears in the wrong direction but the final image is correct as the effect is only applied during display, not job processing.",
    )
