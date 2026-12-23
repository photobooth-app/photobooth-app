"""
AppConfig class providing central config

"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ....utils.media_resizer import FullResamplingMethod, ImageResamplingMethod

RembgModelType = Literal["modnet", "u2netp", "u2net"]


class GroupMediaprocessing(BaseModel):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Process media after capture")

    full_still_length: int = Field(
        json_schema_extra={"computeIntense": True},
        default=1500,
        ge=800,
        le=5000,
        description="Maximum length in pixels of the longer side of a full capture. Smaller images keep their original size. The aspect ratio is preserved. For best performance choose the lowest value that still prints well, e.g. 1500 px on a 6-inch side = 250 dpi.",
    )
    full_image_quality: int = Field(
        default=90,
        ge=1,
        le=100,
        description="JPEG, WebP and AVIF encoding quality for full-size cached and processed images. Clear the cache to refresh existing cached images.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    full_resampling_method: FullResamplingMethod = Field(
        default="bicubic",
        description="Resize method for full-size images and composition. Clear the cache to update existing images.",
    )
    preview_still_length: int = Field(
        default=1200,
        ge=200,
        le=2500,
        description="Minimum dimension of the longer side used to scale preview captures. The shorter side is calculated to keep aspect ratio.",
    )
    thumbnail_still_length: int = Field(
        default=400,
        ge=100,
        le=1000,
        description="Minimum dimension of the longer side used to scale thumbnails of captures. The shorter side is calculated to keep the aspect ratio.",
    )

    display_image_quality: int = Field(
        default=85,
        ge=1,
        le=100,
        description="JPEG, WebP and AVIF encoding quality for previews and thumbnails. Clear the cache to refresh existing cached images.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    display_resampling_method: ImageResamplingMethod = Field(
        default="fast",
        description="Resize method for previews and thumbnails. Fast uses JPEG decoder scaling or bilinear interpolation. Clear the cache to update existing images.",
    )
    video_bitrate: int = Field(
        default=3000,
        ge=1000,
        le=10000,
        description="Video bitrate in kbit/s.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )

    video_compatibility_mode: bool = Field(
        default=True,
        description="Enable for improved video compatibility on iOS devices and Firefox. Might reduce resulting quality slightly.",
    )

    remove_background_model: RembgModelType = Field(
        default="modnet",
        json_schema_extra={"computeIntense": True},
        description="Select from predefined models. Modnet and u2netp are packaged with the app, other models are downloaded on demand and cached, so the app needs internet access on their first use. u2netp is a reduced model that is fastest, modnet is usually only slightly slower but provides good results.",
    )

    fileformat_animations: Literal["mp4", "webp", "avif", "gif"] = Field(
        title="Animation File Format",
        default="webp",
        description="Format in which animations are stored. WebP is recommended. AVIF is a newer format that encodes quickly and produces the smallest files, but is not yet broadly compatible. GIF is deprecated: lower quality (max. 256 colors) and slower to encode, but the most compatible.",
    )

    fileformat_multicamera: Literal["mp4", "webp", "avif", "gif"] = Field(
        title="Wigglegram File Format",
        default="mp4",
        description="Format in which wigglegrams are stored. MP4 (recommended) offers good quality, small files and wide compatibility. WebP and AVIF are alternatives but can't be shared via WhatsApp yet. GIF is deprecated: lower quality (max. 256 colors) and slower to encode.",
    )
