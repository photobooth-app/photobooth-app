"""
AppConfig class providing central config

"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, SerializationInfo, field_serializer

from ..serializer import contextual_serializer_password


class GroupCommon(BaseModel):
    """Common config for photobooth."""

    model_config = ConfigDict(title="Common Config")

    admin_password: SecretStr = Field(
        default=SecretStr("0000"),
        description="Password to access the admin dashboard.",
        min_length=4,
    )

    @field_serializer("admin_password")
    def contextual_serializer(self, value, info: SerializationInfo):
        return contextual_serializer_password(value, info)

    logging_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="DEBUG",
        description="Log verbosity. Logs are written to disk, and the latest log is also shown in the UI.",
    )

    users_delete_to_recycle_dir: bool = Field(
        title="Keep Deleted Files in Recycle Folder",
        default=True,
        description="If enabled, captured files are moved to the recycle directory instead of being permanently deleted. An admin can restore accidentally deleted images manually. If you enable this, please tell your users that deleted captures are still stored.",
    )
