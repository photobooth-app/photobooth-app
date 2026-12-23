from pydantic import BaseModel, ConfigDict, Field

from ..enabled_if import enabled_if
from ..file_suggestions import OptionalImageFile


class FrameOverlay(BaseModel):
    model_config = ConfigDict(title="Frame Overlay", json_schema_extra=enabled_if("enable"))

    enable: bool = Field(
        default=False,
        description="Enable to display the overlay.",
    )
    image: OptionalImageFile = Field(
        # factories are not part of json schema export. path is not json convertible so it would warn and not include the default. using factory, we skip the warning for same outcome.
        default=None,
        description="This frame image is overlaid on the camera images. It determines the size and aspect ratio of the output image during processing. Photos are visible through transparent areas, so the overlay is usually a PNG with transparency.",
    )
    mirror_effect: bool = Field(
        default=False,
        description="Flip the overlay image horizontally. This can be useful when the live preview is mirrored too, as it helps users to gather and align in the scene. Text in the overlay appears reversed, but the final image is correct because the effect is only applied for display, not during processing.",
    )
