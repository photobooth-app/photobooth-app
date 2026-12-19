"""
AppConfig class providing central config

"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt

from ..baseconfig import new_item_default
from ..models.trigger import GpioTrigger, KeyboardTrigger, Trigger, UiTrigger

ParameterUiType = Literal["input", "int"]


class ShareProcessingParameters(BaseModel):
    """Configure additional parameter for the share command to input by the user."""

    model_config = ConfigDict(title="Additional parameters")

    key: str = Field(
        default="copies",
        min_length=4,
        pattern=r"^[a-zA-Z0-9]+$",
        description="Define the parameter key that is replaced in the command. Example: Set to 'copies' to replace {copies} in the command by the value.",
    )
    label: str = Field(
        default="Copies",
        description="Label the field, displayed to the user.",
    )
    ui_type: ParameterUiType = Field(
        default="int",
        description="Display type of the parameter in the UI. 'int' displays ➕➖ buttons in the UI. 'input' displays an input box. This affects only the UI, all parameter are interpreted as strings.",
    )
    default: str = Field(
        default="1",
        description="Default value if the user does not change it.",
    )
    valid_min: str = Field(default="1")
    valid_max: str = Field(default="3")


class ShareProcessing(BaseModel):
    """Configure options to share or print images."""

    model_config = ConfigDict(title="Share/Print Actions")

    share_command: str = Field(
        default="echo {filename}",
        description="Executable and arguments issued to share/print; shell syntax is not supported. Use {filename} as a placeholder for the mediaitem. Also available: {printer_name}, {media_type} and {action_config_name}. Put shell logic in a separate script and invoke that script here.",
    )
    printer_name: str = Field(
        default="PDF",
        description="When the command is to print to a real printer, you can set it's name here and it will be available as {printer_name} in the share command. Doing so allows to check if the printer is idle before a print.",
    )
    check_if_printer_is_idle: bool = Field(
        default=False,
        description="Check if the printer is idle, which is an indicator for availablity. Otherwise the OS may state the printer is busy (actually printing or missing paper, ...). This way, prints can be stopped in the app to avoid flooding the print spooler.",
    )

    ask_user_for_parameter_input: bool = Field(
        default=False,
        description="If enabled, when the share button is activated, a dialog pops up to input below configured parameters.",
    )
    parameters_dialog_caption: str = Field(
        default="Make your choice!",
        description="Caption of the dialog popup displaying the parameters.",
    )
    parameters_dialog_action_icon: str = Field(
        default="print",
        description="Icon used for the action button (any icon from material icons, see documentation).",
    )
    parameters_dialog_action_label: str = Field(
        default="GO",
        description="Text used for the action button as label.",
    )

    parameters: list[ShareProcessingParameters] = Field(
        default=[],
        description="Define input fields the user needs to enter on share.",
    )

    share_blocked_time: NonNegativeInt = Field(
        description="Wait time between shares in seconds. Use 0 to disable the wait.",
    )

    max_shares: int = Field(
        default=0,
        ge=0,
        description="Limit max shares (0 = no limit).",
    )


class ShareConfigurationSet(BaseModel):
    """Configure stages how to process mediaitem before printing on paper."""

    model_config = ConfigDict(title="Process mediaitem before printing on paper")

    name: str = Field(
        default="default print settings",
        description="Name to identify, only used for display in admin center.",
    )

    handles_images_only: bool = Field(
        default=True,
        description="Enable if this share type can handle only still images.",
    )

    processing: ShareProcessing
    trigger: Trigger


class GroupShare(BaseModel):
    """Configure share or print actions."""

    model_config = ConfigDict(title="Define Share and Print Actions")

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
            ShareConfigurationSet(
                name="Share", processing=ShareProcessing(share_blocked_time=3), trigger=Trigger(ui_trigger=UiTrigger(title="Share", icon="share"))
            )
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
                trigger=Trigger(
                    ui_trigger=UiTrigger(show_button=True, title="Direct Print", icon="print"),
                    gpio_trigger=GpioTrigger(pin="23", trigger_on="pressed"),
                    keyboard_trigger=KeyboardTrigger(keycode="p"),
                ),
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
                trigger=Trigger(
                    ui_trigger=UiTrigger(show_button=True, title="Print Copies", icon="print"),
                    gpio_trigger=GpioTrigger(pin="", trigger_on="pressed"),
                    keyboard_trigger=KeyboardTrigger(keycode=""),
                ),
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
                trigger=Trigger(
                    ui_trigger=UiTrigger(show_button=True, title="Send Mail", icon="mail"),
                    gpio_trigger=GpioTrigger(pin="", trigger_on="pressed"),
                    keyboard_trigger=KeyboardTrigger(keycode=""),
                ),
            ),
        ],
        description="Share or print mediaitems.",
    )
