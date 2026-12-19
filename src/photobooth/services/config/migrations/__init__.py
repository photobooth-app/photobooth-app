"""Upgrade only the app's JSON source, before settings overrides are merged."""

from typing import Any

from pydantic_settings import JsonConfigSettingsSource

from .cameras import migrate_indices
from .texts import migrate_texts
from .triggers import migrate_triggers


def migrate_config(data: dict[str, Any]) -> dict[str, Any]:
    if "cameras" in data:
        data = {**data, "cameras": migrate_indices(data["cameras"])}
    return migrate_triggers(migrate_texts(data))


class AppJsonSource(JsonConfigSettingsSource):
    def __call__(self) -> dict[str, Any]:
        return migrate_config(super().__call__())
