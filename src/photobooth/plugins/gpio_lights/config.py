from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import SettingsConfigDict

from ... import CONFIG_PATH
from ...services.config.baseconfig import BaseConfig
from ...services.config.enabled_if import enabled_if
from ...services.config.ui_labels import ui_labels

Events = Literal["on@countdown_start", "on@start", "off@after_capture", "off@after_finished"]


class GpioLight(BaseModel):
    model_config = ConfigDict(title="GPIO Light", json_schema_extra=enabled_if("enable", keep=("description",)))

    enable: bool = Field(
        default=True,
        description="Enable this light.",
    )

    description: str = Field(default="main light")

    gpio_pin: int = Field(
        title="GPIO Pin",
        default=2,
        description="GPIO pin to control a light.",
    )
    active_high: bool = Field(
        default=False,
        description="Enable if the light switches on with a high level (3.3V) on the pin; disable if it switches on with a low level (0V).",
    )
    events: list[Events] = Field(
        description="Switch the lights on or off when the listed events occur. On app shutdown all lights are switched off.",
        default=["on@countdown_start", "off@after_capture"],
    )


class GpioLightsConfig(BaseConfig):
    model_config = SettingsConfigDict(
        title="GPIO Lights Plugin Config",
        json_file=f"{CONFIG_PATH}plugin_gpiolights.json",
        env_prefix="gpiolights-",
        json_schema_extra=ui_labels("GPIO Lights", enabled="Enabled", gpio_lights="Lights"),
    )

    enabled: bool = Field(
        default=False,
        description="Enable to start the plugin at app startup.",
    )

    gpio_lights: list[GpioLight] = Field(
        title="GPIO Lights",
        default=[GpioLight()],
        description="List of GPIO pins to control lights.",
    )
