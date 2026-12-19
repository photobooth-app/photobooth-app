"""Stable, case-sensitive identifiers for references inside configuration lists."""

import secrets
from collections.abc import Collection
from random import Random
from string import ascii_letters, digits
from typing import Annotated

from pydantic import StringConstraints

ConfigId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9]{8}$")]
_ALPHABET = ascii_letters + digits


def new_config_id(used: Collection[str] = (), *, migration_seed: str | None = None) -> ConfigId:
    # Old files can be read repeatedly before the user first saves the migration.
    choose = secrets.choice if migration_seed is None else Random(migration_seed).choice
    while True:
        candidate = "".join(choose(_ALPHABET) for _ in range(8))
        if candidate not in used:
            return candidate
