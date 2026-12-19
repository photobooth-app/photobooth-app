"""Shared image and font file suggestions for JSON Forms."""

from typing import Annotated

from pydantic import Field, FilePath

IMAGE_SUFFIXES = (
    ".jpeg",
    ".jpg",
    ".jfif",
    ".jp2",
    ".j2k",
    ".jpc",
    ".jpf",
    ".jpx",
    ".j2c",  # JPEG 2000
    ".png",
    ".apng",
    ".webp",
    ".avif",
    ".gif",
    ".bmp",
    ".tif",
    ".tiff",
    ".svg",
)
FONT_SUFFIXES = (".ttf", ".otf", ".ttc", ".otc")

_IMAGE_FIELD = Field(json_schema_extra={"list_api": "/api/admin/enumerate/userfiles/images"})
_FONT_FIELD = Field(json_schema_extra={"list_api": "/api/admin/enumerate/userfiles/fonts"})

ImageFile = Annotated[FilePath, _IMAGE_FIELD]
OptionalImageFile = Annotated[FilePath | None, _IMAGE_FIELD]
OptionalFontFile = Annotated[FilePath | None, _FONT_FIELD]
