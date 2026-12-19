"""One ID namespace for all capture and share actions."""

from typing import Annotated, Any, Literal, get_args

from pydantic import Field

from .config_id import ConfigId

ActionType = Literal["image", "collage", "animation", "video", "multicamera"]
CAPTURE_TYPES: tuple[ActionType, ...] = get_args(ActionType)
ACTION_SOURCES: dict[str, Any] = {**{f"actions.{kind}": kind.title() for kind in CAPTURE_TYPES}, "share.actions": "Share"}
ActionId = Annotated[ConfigId, Field(json_schema_extra={"ui_schema_extra": {"config_id": True, "id_sources": list(ACTION_SOURCES)}})]
SYSTEM = {"system.shutdown": "Shut down", "system.reboot": "Reboot"}
JOB = {"job.next": "Confirm / continue", "job.reject": "Reject capture", "job.abort": "Abort job"}
_REFERENCE: dict[str, Any] = {"sources": ACTION_SOURCES, "value": "id", "label": "name"}
ActionReference = Annotated[ConfigId, Field(title="Action", json_schema_extra={"ui_schema_extra": {"reference": _REFERENCE}})]
_GPIO_REFERENCE: dict[str, Any] = {**_REFERENCE, "fixed": {"System": SYSTEM, "Job control": JOB}}
GpioReference = Annotated[str, Field(title="Action", json_schema_extra={"ui_schema_extra": {"reference": _GPIO_REFERENCE}})]

# Stable factory IDs keep partial configurations and factory resets consistent.
IMAGE = "Image001"
COLLAGE = "Collage1"
ANIMATION = "Animate1"
VIDEO = "Video001"
MULTICAMERA = "Wiggle01"
PRINT = "Print001"
COPIES = "Copies01"
MAIL = "Mail0001"


class UnknownActionError(LookupError):
    """The ID is missing, ambiguous or belongs to the wrong service."""
