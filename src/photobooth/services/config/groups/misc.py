"""
AppConfig class providing central config

"""

import secrets
from collections.abc import Iterator

from pydantic import BaseModel, ConfigDict, Field, SecretStr, SerializationInfo, field_serializer

from ..baseconfig import SaveIssue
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

    mcp_api_key: SecretStr = Field(
        default=SecretStr(""),
        title="MCP API key",
        description="Allows AI agents to set up actions and to take test photos via MCP at /mcp. Use a random key of at least 16 characters. Leave empty to disable MCP.",
    )

    @field_serializer("secret", "mcp_api_key")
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

    def save_issues(self) -> Iterator[SaveIssue]:
        if 0 < len(self.mcp_api_key.get_secret_value()) < 16:
            yield SaveIssue(("mcp_api_key",), "Use an API key of at least 16 characters or leave it empty.")
