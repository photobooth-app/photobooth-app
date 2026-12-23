"""Declare which settings only matter while a switch is on, so the admin frontend can lock them.

Each dependent field gets ui_schema_extra.enabled_if with the name of a boolean sibling. A switch may depend on
another switch, the frontend follows the chain. Nothing is validated, locked values are kept and saved.

    model_config = ConfigDict(json_schema_extra=enabled_if(use_custom_color=("custom_color",)))
"""

from collections.abc import Callable
from typing import Any


def enabled_if(master: str | None = None, *, keep: tuple[str, ...] = (), **switches: tuple[str, ...]) -> Callable[[dict[str, Any]], None]:
    """Use as json_schema_extra of a model.

    master switches all other fields except those in keep, switches name their dependent fields and take precedence.
    A subclass declaring its own replaces the one of its base class.
    """

    def apply(schema: dict[str, Any]) -> None:
        properties = schema["properties"]
        flags = {field: master for field in properties if master and field != master and field not in keep}
        flags.update({field: flag for flag, fields in switches.items() for field in fields})

        for field, flag in flags.items():
            if properties[flag].get("type") != "boolean":
                raise ValueError(f"{flag} is not a switch")
            # the nested dict may be shared with other fields, so it must not be changed in place
            properties[field]["ui_schema_extra"] = {**properties[field].get("ui_schema_extra", {}), "enabled_if": flag}

    return apply
