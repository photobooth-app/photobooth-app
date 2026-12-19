from typing import Annotated, Any

from pydantic import PlainSerializer, SerializationInfo
from pydantic_extra_types.color import Color

# Pydantic otherwise serializes e.g. #ffffff as "white", which is not a hex input.
HexColor = Annotated[Color, PlainSerializer(lambda color: color.as_hex(format="long"), return_type=str, when_used="json")]


def contextual_serializer_password(value: Any, info: SerializationInfo):
    if info.context:
        if info.context.get("secrets_is_allowed", False):
            return value.get_secret_value()

    return "************"
