from pydantic import Field, HttpUrl
from pydantic_settings import SettingsConfigDict

from photobooth import CONFIG_PATH

from ...services.config.baseconfig import BaseConfig
from ...services.config.ui_labels import ui_labels
from .models import HttpRequestParameters, TaskCommand, TaskHttpRequest


class CommanderConfig(BaseConfig):
    model_config = SettingsConfigDict(
        title="Commander Plugin Config",
        json_file=f"{CONFIG_PATH}plugin_commander.json",
        env_prefix="commander-",
        json_schema_extra=ui_labels(
            "Commander", enable_tasks_processing="Task Processing", tasks_httprequests="HTTP Tasks", tasks_commands="Command Tasks"
        ),
    )

    enable_tasks_processing: bool = Field(
        default=False,
        description="Master switch for all tasks below.",
    )

    tasks_httprequests: list[TaskHttpRequest] = Field(
        title="HTTP Tasks",
        description="Send HTTP requests.",
        default=[
            TaskHttpRequest(
                name="demo http request to index page",
                url=HttpUrl("http://127.0.0.1:8000/"),
                parameter=[
                    HttpRequestParameters(key="event_key", value="{event}"),
                    HttpRequestParameters(key="mediaitem_type", value="{mediaitem_type}"),
                    HttpRequestParameters(key="demoparameter", value="demovalue"),
                ],
            ),
        ],
    )
    tasks_commands: list[TaskCommand] = Field(
        title="Command Tasks",
        description="Run commands on the system the app is running on.",
        default=[
            TaskCommand(
                enabled=True,
                name="demo command",
                command="echo this echoed on event {event} for mediaitem_type {mediaitem_type}!",
            )
        ],
    )
