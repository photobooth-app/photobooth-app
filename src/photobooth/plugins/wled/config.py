from pydantic import BaseModel, ConfigDict, Field
from pydantic_settings import SettingsConfigDict

from ... import CONFIG_PATH
from ...services.config.baseconfig import BaseConfig
from ...services.config.enabled_if import enabled_if
from ...services.config.ui_labels import ui_labels


class Common(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if("enabled"))

    enabled: bool = Field(
        default=False,
        description="Use WLED LEDs to give feedback during countdown and capture.",
    )
    serial_port: str = Field(
        default="",
        description="Serial port the WLED device is connected to.",
        json_schema_extra={"list_api": "/api/admin/enumerate/serialports"},
    )

    use_separate_thrill_presets: bool = Field(
        default=False,
        description="Use separate countdown presets for photo, video and multicamera captures. This is useful if you have several cameras and the animation should point to the active lens. You need to add the presets 20, 21 and 22 to the WLED module. See the documentation for details and reference presets to download.",
    )


class WledConfig(BaseConfig):
    model_config = SettingsConfigDict(
        title="WLED Plugin Config",
        json_file=f"{CONFIG_PATH}plugin_wled.json",
        env_prefix="wled-",
        json_schema_extra=ui_labels("WLED", common="Common"),
    )

    common: Common = Common()
