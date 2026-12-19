import logging
from typing import Any

logger = logging.getLogger(__name__)


def migrate_legacy_texts(data: Any, prefix: str = "") -> Any:
    """Move legacy text keys to the canvas elements keys. Texts in legacy configs have no type, so it's set explicitly."""
    if not isinstance(data, dict):
        return data

    data = dict(data)
    for suffix in ("_enable", ""):
        old_key, new_key = f"{prefix}texts{suffix}", f"{prefix}elements{suffix}"
        if old_key not in data:
            continue

        old_value = data.pop(old_key)
        if new_key in data:
            continue  # new key wins if both are present

        if isinstance(old_value, list):
            old_value = [{"type": "text", **entry} if isinstance(entry, dict) else entry for entry in old_value]
            if any(isinstance(entry, dict) and entry.get("rotate", 0) != 0 for entry in old_value):
                logger.warning(
                    f"migrated legacy '{old_key}' to '{new_key}'. Rotated texts now rotate around their own center "
                    "instead of the canvas center, please check their position."
                )

        data[new_key] = old_value

    return data


def migrate_texts(data: dict) -> dict:
    actions = data.get("actions")
    if not isinstance(actions, dict):
        return data
    actions = actions.copy()
    for kind, prefix in (("image", ""), ("collage", "canvas_")):
        rows = actions.get(kind)
        if isinstance(rows, list):
            actions[kind] = [
                {**row, "processing": migrate_legacy_texts(row["processing"], prefix)} if isinstance(row, dict) and "processing" in row else row
                for row in rows
            ]
    return {**data, "actions": actions}
