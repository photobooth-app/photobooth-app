from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator

from ...database.types import MediaitemTypes
from ...services.config.enabled_if import enabled_if

eventHooksService = Literal["init", "start", "stop"]
eventHooksStatemachine = Literal["counting", "capture", "captured", "finished"]
eventHooksAcquisition = Literal["capture_still", "capture_multicam", "capture_video"]
eventHooks = Literal[eventHooksService, eventHooksStatemachine, eventHooksAcquisition]
requestMethods = Literal["get", "post", "patch", "put", "delete"]
locationOfAdditionalParameters = Literal["query", "body"]


class HttpRequestParameters(BaseModel):
    model_config = ConfigDict(title="Request Parameter")

    key: str = Field(
        description="Name of the parameter in the HTTP request.",
    )
    value: str = Field(
        description=(
            "Value assigned to the key in the request (key=value). Placeholders {event} and {mediaitem_type} are replaced "
            "by their values. The {filepath} placeholder is the absolute path of the presented media item and is only "
            "available for the finished event."
        ),
    )
    where: locationOfAdditionalParameters = Field(
        description="Parameters can be sent in the URL as query parameter (usually for get requests like ?key=value) or "
        "in the request body (usually when method is POST)",
        default="query",
    )


class TaskBase(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if("enabled", keep=("name",)))

    enabled: bool = Field(
        description="Run this task when the event occurs.",
        default=True,
    )
    name: str = Field(
        description="Name chosen by the user to distinguish between multiple tasks. Used for display only.",
        default="default task",
    )
    event: list[eventHooks] = Field(
        description="Task is run for every selected event.",
        default=["finished"],
    )
    filter_mediaitem_types: list[MediaitemTypes] = Field(
        title="Media Item Types",
        description="During job-related events (counting, capture, captured, finished), the task execution can be filtered by types. "
        "If nothing is selected, the task is executed for all types, otherwise only for the chosen ones.",
        default=[],
    )

    @field_validator("event", mode="before")
    def _map_deprecated_record(cls, v):
        return ["capture_video" if x == "record" else x for x in v]

    delay_before: float = Field(
        description="Seconds to delay the task after the event occurred. Note that this delay can't be cancelled.",
        default=0,
        ge=0,
        le=10,
    )

    wait_until_completed: bool = Field(
        description=(
            "Pause the process that triggered the event until the task has finished or failed. Usually not recommended "
            "because it makes the app less responsive."
        ),
        default=False,
    )
    timeout: int = Field(
        description="Abort task after timeout.",
        default=5,
    )


class TaskHttpRequest(TaskBase):
    model_config = ConfigDict(title="HTTP Task")

    url: HttpUrl = Field(
        title="URL",
        description="URL to send the request to.",
    )
    method: requestMethods = Field(
        description="Method to send the request.",
        default="get",
    )
    body_parameters_as_json: bool = Field(
        title="Send Body as JSON",
        description="If enabled, the parameters with location 'body' are sent as JSON, otherwise as form data.",
        default=True,
    )
    parameter: list[HttpRequestParameters] = Field(
        description="Add parameters to the request. Parameters can be added to the URL (?key=val) or to the body.",
        default=[],
    )


class TaskCommand(TaskBase):
    model_config = ConfigDict(title="Command Task")

    command: str = Field(
        description=(
            "Command to run. Placeholders {event} and {mediaitem_type} are replaced by their values. The {filepath} "
            "placeholder is the absolute path of the presented media item and is only available for the finished event."
        ),
    )
