"""Upgrade only the app's JSON source, before settings overrides are merged."""

from typing import Any

from pydantic_settings import JsonConfigSettingsSource

from .cameras import migrate_cameras
from .texts import migrate_texts
from .triggers import migrate_triggers


def migrate_config(data: dict[str, Any]) -> dict[str, Any]:
    processing = data.get("mediaprocessing")
    if isinstance(processing, dict):
        fast = {key: "bicubic" for key in ("full_resampling_method", "display_resampling_method") if processing.get(key) == "fast"}
        data = {**data, "mediaprocessing": {**processing, **fast}}
    if "cameras" in data:
        data = {**data, "cameras": migrate_cameras(data["cameras"])}
    return migrate_triggers(migrate_texts(data))


class AppJsonSource(JsonConfigSettingsSource):
    def __call__(self) -> dict[str, Any]:
        return migrate_config(super().__call__())
