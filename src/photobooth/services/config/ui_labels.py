"""Short names of a configuration and its sections for the navigation of the admin frontend.

model_config = SettingsConfigDict(json_schema_extra=ui_labels("WLED", common="Common"))
"""

from collections.abc import Callable
from typing import Any


def ui_labels(tab: str, **sections: str) -> Callable[[dict[str, Any]], None]:
    """Use as json_schema_extra of a configuration, it adds ui_schema_extra.label to the schema and its top level fields."""

    def apply(schema: dict[str, Any]) -> None:
        targets = [(schema, tab), *((schema["properties"][name], label) for name, label in sections.items())]
        for target, label in targets:
            target["ui_schema_extra"] = {**target.get("ui_schema_extra", {}), "label": label}

    return apply
