"""
AppConfig class providing central config

"""

import secrets

from pydantic import BaseModel, ConfigDict, Field, SecretStr, SerializationInfo, field_serializer

from ..serializer import contextual_serializer_password


class GroupMisc(BaseModel):
    """
    Quite advanced or experimental, usually not necessary to touch. Can change any time.
    """

    model_config = ConfigDict(title="Miscellaneous Config")

    secret: SecretStr = Field(
        default_factory=lambda: SecretStr(secrets.token_hex(16)),
        min_length=8,
        max_length=64,
        description="Secret used to sign login tokens. If you change it, everyone has to sign in again.",
    )

    @field_serializer("secret")
    def serialize_secret(self, value: SecretStr, info: SerializationInfo):
        return contextual_serializer_password(value, info)

    cmd_shutdown: str = Field(
        title="Shutdown Command",
        default="shutdown now",
        description="Command to shut down when requested by the app. Change it if you have a custom UPS solution that needs to power off properly.",
    )

    cmd_reboot: str = Field(
        title="Reboot Command",
        default="reboot",
        description="Command to reboot when requested by the app. Change it if you have a custom UPS solution that needs to power off properly.",
    )
