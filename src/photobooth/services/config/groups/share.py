"""
AppConfig class providing central config

"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from .. import action_ids
from ..baseconfig import new_item_default
from ..enabled_if import enabled_if

ParameterUiType = Literal["input", "int"]


class ShareProcessingParameters(BaseModel):
    """Configure additional parameter for the share command to input by the user."""

    model_config = ConfigDict(title="Additional parameters")

    key: str = Field(
        default="copies",
        min_length=4,
        pattern=r"^[a-zA-Z0-9]+$",
        description="Name of the placeholder in the command. Example: set to 'copies' to replace {copies} in the command with the value.",
    )
    label: str = Field(
        default="Copies",
        description="Field label shown to the user.",
    )
    ui_type: ParameterUiType = Field(
        title="Input Type",
        default="int",
        description="Display type of the parameter in the UI. 'int' shows ➕➖ buttons, 'input' shows an input box. This only affects the UI, all parameters are treated as strings.",
    )
    default: str = Field(
        default="1",
        description="Default value if the user does not change it.",
    )
    valid_min: str = Field(title="Minimum", default="1")
    valid_max: str = Field(title="Maximum", default="3")


class ShareProcessing(BaseModel):
    """Configure options to share or print images."""

    model_config = ConfigDict(
        title="Share/Print Actions",
        json_schema_extra=enabled_if(
            ask_user_for_parameter_input=("parameters_dialog_caption", "parameters_dialog_action_icon", "parameters_dialog_action_label")
        ),
    )

    share_command: str = Field(
        default="echo {filename}",
        description="Executable and arguments issued to share/print; shell syntax is not supported. Use {filename} as a placeholder for the media item. Also available: {printer_name}, {media_type} and {action_config_name}. Put shell logic in a separate script and invoke that script here.",
    )
    printer_name: str = Field(
        default="PDF",
        description="If the command prints to a real printer, you can set its name here and it is available as {printer_name} in the share command. This also lets the app check whether the printer is idle before printing.",
    )
    check_if_printer_is_idle: bool = Field(
        title="Check Printer Status",
        default=False,
        description="Check the printer status before printing. If the printer is not ready (still printing, out of paper, ...), the print is rejected so jobs don't pile up in the print queue.",
    )

    ask_user_for_parameter_input: bool = Field(
        title="Ask for Parameters",
        default=False,
        description="If enabled, the share button opens a dialog asking for the parameters configured below.",
    )
    parameters_dialog_caption: str = Field(
        title="Dialog Title",
        default="Make your choice!",
        description="Caption of the dialog popup displaying the parameters.",
    )
    parameters_dialog_action_icon: str = Field(
        title="Dialog Button Icon",
        default="print",
        description="Icon used for the action button (any icon from material icons, see documentation).",
    )
    parameters_dialog_action_label: str = Field(
        title="Dialog Button Label",
        default="GO",
        description="Text used for the action button as label.",
    )

    parameters: list[ShareProcessingParameters] = Field(
        default=[],
        description="Define the input fields the user needs to fill in when sharing.",
    )

    share_blocked_time: NonNegativeInt = Field(
        description="Wait time between shares in seconds. Use 0 to disable the wait.",
    )

    max_shares: int = Field(
        default=0,
        ge=0,
        description="Maximum number of shares (0 = unlimited).",
    )


class ShareConfigurationSet(BaseModel):
    """Configure stages how to process mediaitem before printing on paper."""

    model_config = ConfigDict(title="Process media item before sharing or printing")

    name: str = Field(
        default="default print settings",
        description="Name shown when assigning triggers and used for {action_config_name} in share commands.",
    )

    handles_images_only: bool = Field(
        default=True,
        description="Enable if this share type can handle only still images.",
    )

    processing: ShareProcessing
    id: action_ids.ActionId = Field(title="ID")


class GroupShare(BaseModel):
    """Configure share or print actions."""

    model_config = ConfigDict(
        title="Define Share and Print Actions",
        json_schema_extra=enabled_if(sharing_enabled=("actions",), check_link_connection=("check_link_timeout",)),
    )

    sharing_enabled: bool = Field(
        default=True,
        description="Enable sharing service in general.",
    )

    check_link_connection: bool = Field(
        default=True,
        description="Before a QR code is shown, check that the server behind the link answers (HEAD request). Links to unreachable servers are not displayed, so guests do not scan a dead link.",
    )

    check_link_timeout: float = Field(
        default=2.0,
        ge=0.5,
        le=10.0,
        description="Seconds to wait for the answer of the server when checking a link.",
    )

    actions: list[ShareConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            ShareConfigurationSet(name="Share", processing=ShareProcessing(share_blocked_time=3), id=action_ids.PRINT), exclude={"id"}
        ),
        default=[
            ShareConfigurationSet(
                name="Printing",
                handles_images_only=True,
                processing=ShareProcessing(
                    share_command="echo printing {filename} on {printer_name} media_type={media_type} action_config_name={action_config_name} copies={copies}",
                    ask_user_for_parameter_input=False,
                    share_blocked_time=3,
                    parameters=[ShareProcessingParameters()],
                ),
                id=action_ids.PRINT,
            ),
            ShareConfigurationSet(
                name="Printing copies",
                handles_images_only=True,
                processing=ShareProcessing(
                    share_command="echo printing {filename} on {printer_name} media_type={media_type} action_config_name={action_config_name} copies={copies}",
                    ask_user_for_parameter_input=True,
                    parameters_dialog_caption="How many copies?",
                    share_blocked_time=3,
                    parameters=[ShareProcessingParameters()],
                ),
                id=action_ids.COPIES,
            ),
            ShareConfigurationSet(
                name="Mailing action",
                handles_images_only=False,
                processing=ShareProcessing(
                    share_command="echo {filename} media_type={media_type} action_config_name={action_config_name} to mail {mail}",
                    ask_user_for_parameter_input=True,
                    parameters_dialog_caption="E-Mail your image...",
                    parameters_dialog_action_icon="mail",
                    parameters_dialog_action_label="Send",
                    share_blocked_time=3,
                    parameters=[
                        ShareProcessingParameters(
                            key="mail",
                            label="E-Mail address",
                            ui_type="input",
                            default="me@mgineer85.de",
                            valid_min="5",
                            valid_max="128",
                        ),
                    ],
                ),
                id=action_ids.MAIL,
            ),
        ],
        description="Share or print media items.",
    )
