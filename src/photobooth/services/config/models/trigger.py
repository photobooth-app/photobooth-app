from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_extra_types.color import Color

from ..action_ids import JOB, SYSTEM, ActionReference, GpioReference
from ..enabled_if import enabled_if
from ..serializer import HexColor

TriggerType = Literal["pressed", "released", "longpress"]


class BaseTrigger(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if("enabled"))

    enabled: bool = True


class UiTrigger(BaseTrigger):
    action_id: ActionReference
    model_config = ConfigDict(title="UI button", json_schema_extra=enabled_if("enabled", use_custom_color=("custom_color",)))
    title: str = Field(
        default="",
        description="Label used for the button.",
    )
    icon: str = Field(
        default="",
        description="Material icon name for the button.",
    )
    use_custom_color: bool = Field(
        default=False,
        description="Use custom color for button.",
    )
    custom_color: HexColor = Field(
        default=Color("#196cb0"),
        description="Custom color for the button.",
    )


class KeyboardTrigger(BaseTrigger):
    action_id: ActionReference
    model_config = ConfigDict(title="Keyboard shortcut")
    keycode: str = Field(
        default="",
        title="Key",
        json_schema_extra={"uniqueEnabled": ["keycode"]},
        description="Case-sensitive browser key value, e.g. i, Enter or a single space.",
    )


BCM_PATTERN = r"^(?:[0-9]|1[0-9]|2[0-7])$"


class GpioTrigger(BaseTrigger):
    action_id: GpioReference
    model_config = ConfigDict(title="GPIO binding")
    pin: str = Field(
        default="",
        description="BCM pin number on the Raspberry Pi 40-pin header (0–27).",
        json_schema_extra={
            "gpioBinding": {
                "pattern": BCM_PATTERN,
                "system": list(SYSTEM),
                "job": list(JOB),
                "share": "share.actions",
            }
        },
    )
    trigger_on: TriggerType = Field(
        default="pressed",
        json_schema_extra={"requiresLongpress": list(SYSTEM)},
        description="If a long press is also assigned to this pin, the short press fires on release, and holding the button fires only the long press.",
    )
