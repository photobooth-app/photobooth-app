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
        description="Secret used to sign authentication tokens. If changed, login authorization is invalidated.",
    )

    @field_serializer("secret")
    def serialize_secret(self, value: SecretStr, info: SerializationInfo):
        return contextual_serializer_password(value, info)

    cmd_shutdown: str = Field(
        default="shutdown now",
        description="Command to shutdown when requested by the app. Change it if you have custom UPS solutions that need to poweroff properly.",
    )

    cmd_reboot: str = Field(
        default="reboot",
        description="Command to reboot when requested by the app. Change it if you have custom UPS solutions that need to poweroff properly.",
    )
