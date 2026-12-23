from typing import Literal, get_args

from pydantic import Field
from pydantic_settings import SettingsConfigDict

from ... import CONFIG_PATH
from ...services.config.baseconfig import BaseConfig
from ...services.config.ui_labels import ui_labels

available_filter = Literal[
    "_1977",
    "aden",
    "amaro",
    "ashby",
    "brannan",
    "brooklyn",
    "charmes",
    "clarendon",
    "crema",
    "dogpatch",
    "earlybird",
    "gingham",
    "ginza",
    "hefe",
    "helena",
    "hudson",
    "inkwell",
    "juno",
    "kelvin",
    "lark",
    "lofi",
    "ludwig",
    "maven",
    "mayfair",
    "moon",
    "nashville",
    "perpetua",
    "poprocket",
    "reyes",
    "rise",
    "sierra",
    "skyline",
    "slumber",
    "stinson",
    "sutro",
    "toaster",
    "valencia",
    "walden",
    "willow",
    "xpro2",
]


class FilterPilgram2Config(BaseConfig):
    model_config = SettingsConfigDict(
        title="Filter Stage Pilgram2 Plugin Config",
        json_file=f"{CONFIG_PATH}plugin_filter_pilgram2.json",
        env_prefix="filter-pilgram2-",
        json_schema_extra=ui_labels("Pilgram2 Filter", add_userselectable_filter="Offer to Users", userselectable_filter="Selectable Filters"),
    )

    add_userselectable_filter: bool = Field(
        title="Offer to Users",
        default=True,
        description="Let users choose these filters.",
    )
    userselectable_filter: list[available_filter] = Field(
        title="Selectable Filters",
        default=[f for f in get_args(available_filter)],
        description="Select the filters users can choose from. Filters not selected here are still available in the admin configuration.",
    )
