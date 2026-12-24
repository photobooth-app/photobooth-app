"""Upgrade only the app's JSON source, before settings overrides are merged."""

from typing import Any

from pydantic_settings import JsonConfigSettingsSource

from .cameras import migrate_digicamcontrol, migrate_indices, migrate_orientations
from .texts import migrate_texts
from .triggers import migrate_triggers


def migrate_config(data: dict[str, Any]) -> dict[str, Any]:
    processing = data.get("mediaprocessing")
    if isinstance(processing, dict) and processing.get("full_resampling_method") == "fast":
        data = {**data, "mediaprocessing": {**processing, "full_resampling_method": "bicubic"}}
    if "cameras" in data:
        # after the indices: these count the digiCamControl cameras as well
        data = {**data, "cameras": migrate_digicamcontrol(migrate_orientations(migrate_indices(data["cameras"])))}
    return migrate_triggers(migrate_texts(data))


class AppJsonSource(JsonConfigSettingsSource):
    def __call__(self) -> dict[str, Any]:
        return migrate_config(super().__call__())
