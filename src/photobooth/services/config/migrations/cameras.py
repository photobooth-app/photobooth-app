from typing import Any

from pydantic import TypeAdapter

from ..config_id import new_config_id
from ..groups.cameras import _DEFAULT_ID, _ROLES, GroupBackend


def migrate_indices(data: Any) -> Any:

    if not isinstance(data, dict) or any(f"backend_{role}_id" in data for role in _ROLES):
        return data
    if "group_backends" not in data and not any(f"index_backend_{role}" in data for role in _ROLES):
        return data

    # The old acquisition service indexed only enabled entries, in list order.
    data = data.copy()
    entries = data.get("group_backends")
    active = [_DEFAULT_ID]
    used = {_DEFAULT_ID}
    if isinstance(entries, list):
        used.update(entry["id"] for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str))
        active = []
        migrated = []
        for index, entry in enumerate(entries):
            if isinstance(entry, dict):
                entry = entry.copy()
                if "id" not in entry:
                    entry["id"] = new_config_id(used, migration_seed=f"camera-{index}")
                    used.add(entry["id"])
                if TypeAdapter(bool).validate_python(entry.get("enabled", True)):
                    active.append(entry["id"])
            elif isinstance(entry, GroupBackend):
                used.add(entry.id)
                if entry.enabled:
                    active.append(entry.id)
            migrated.append(entry)
        data["group_backends"] = migrated

    for role in _ROLES:
        index = TypeAdapter(int).validate_python(data.pop(f"index_backend_{role}", 0))
        # Leave invalid legacy references unresolved so the editor can repair them.
        data[f"backend_{role}_id"] = active[index] if 0 <= index < len(active) else new_config_id(used, migration_seed=f"missing-{role}")
    return data
