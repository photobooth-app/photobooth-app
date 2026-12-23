from collections.abc import Iterator
from typing import Any, get_args

import jsonref
import pytest
from pydantic import BaseModel, ConfigDict

from photobooth.plugins.commander.config import CommanderConfig
from photobooth.plugins.filter_ai_restyler.config import FilterAiRestylerConfig
from photobooth.plugins.gpio_lights.config import GpioLightsConfig
from photobooth.plugins.synchronizer.config import SynchronizerConfig
from photobooth.plugins.wled.config import WledConfig
from photobooth.services.config.appconfig_ import AppConfig
from photobooth.services.config.enabled_if import enabled_if
from photobooth.services.config.groups import cameras

_UNIONS = (cameras.BackendsBase, cameras.BackendsLinux, cameras.BackendsWindows, cameras.BackendsDarwin)
_CAMERAS = [model for union in _UNIONS for model in (get_args(union) or (union,))]
_MODELS = [AppConfig, CommanderConfig, FilterAiRestylerConfig, GpioLightsConfig, SynchronizerConfig, WledConfig, *_CAMERAS]


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    return jsonref.replace_refs(model.model_json_schema(), merge_props=True, proxies=False)


def _objects(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        if "properties" in node:
            yield node["properties"]
        for value in node.values():
            yield from _objects(value)
    elif isinstance(node, list):
        for value in node:
            yield from _objects(value)


def _flags(properties: dict[str, Any]) -> dict[str, str]:
    return {name: field["ui_schema_extra"]["enabled_if"] for name, field in properties.items() if "enabled_if" in field.get("ui_schema_extra", {})}


@pytest.mark.parametrize("model", _MODELS)
def test_enabled_if_refers_to_a_switch_without_cycles(model):
    for properties in _objects(_schema(model)):
        flags = _flags(properties)
        for name, flag in flags.items():
            assert properties[flag]["type"] == "boolean"
            seen = {name}
            while flag:
                assert flag not in seen, f"{name} depends on itself"
                seen.add(flag)
                flag = flags.get(flag)


def test_switches_of_inherited_models_are_complete():
    v4l2 = _flags(_schema(cameras.GroupCameraV4l2)["properties"])
    button = _flags(_schema(AppConfig)["properties"]["triggers"]["properties"]["buttons"]["items"]["properties"])

    assert v4l2["camera_standby_when_inactive_time"] == "camera_standby_when_inactive"
    assert v4l2["HIRES_CAM_RESOLUTION_WIDTH"] == "switch_to_high_resolution_for_stills"
    assert button["custom_color"] == "use_custom_color"
    assert button["use_custom_color"] == "enabled"


def test_enabled_if_does_not_leak_into_shared_field_metadata():
    shared = {"ui_schema_extra": {"slider": True}}
    schema = {"properties": {"on": {"type": "boolean"}, "value": {**shared}}}

    enabled_if("on")(schema)

    assert schema["properties"]["value"]["ui_schema_extra"] == {"slider": True, "enabled_if": "on"}
    assert shared == {"ui_schema_extra": {"slider": True}}


def test_enabled_if_rejects_a_field_which_is_no_switch():
    class Wrong(BaseModel):
        model_config = ConfigDict(json_schema_extra=enabled_if(name=("value",)))

        name: str = ""
        value: str = ""

    with pytest.raises(ValueError, match="not a switch"):
        Wrong.model_json_schema()
