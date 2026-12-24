import logging
from typing import Any

from pydantic import TypeAdapter

from ..config_id import new_config_id
from ..groups.cameras import _DEFAULT_ID, _ROLES, GroupBackend

logger = logging.getLogger(__name__)

_LEGACY_ORIENTATIONS = {
    "5: 90°": "5: 90° mirrored",
    "6: 90° mirrored": "6: 90°",
    "7: 270°": "7: 270° mirrored",
    "8: 270° mirrored": "8: 270°",
}


def migrate_orientations(data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    entries = data.get("group_backends")
    if not isinstance(entries, list):
        return data

    changed = False
    migrated = []
    for entry in entries:
        if isinstance(entry, dict) and isinstance(entry.get("backend_config"), dict):
            backend_cfg = entry["backend_config"]
            orientation = backend_cfg.get("orientation")
            if isinstance(orientation, str) and orientation in _LEGACY_ORIENTATIONS:
                entry = {**entry, "backend_config": {**backend_cfg, "orientation": _LEGACY_ORIENTATIONS[orientation]}}
                changed = True
        migrated.append(entry)

    return {**data, "group_backends": migrated} if changed else data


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


def migrate_digicamcontrol(data: Any) -> Any:
    """The digiCamControl backend was removed: drop its cameras and give their roles to another one."""
    if not isinstance(data, dict):
        return data
    entries = data.get("group_backends")
    if not isinstance(entries, list):
        return data

    def is_digicamcontrol(entry: Any) -> bool:
        backend_config = entry.get("backend_config") if isinstance(entry, dict) else None
        return isinstance(backend_config, dict) and backend_config.get("backend_type") == "Digicamcontrol"

    removed_ids = [entry.get("id") for entry in entries if is_digicamcontrol(entry)]
    if not removed_ids:
        return data

    kept = [entry for entry in entries if not is_digicamcontrol(entry)]
    enabled_ids = [
        entry["id"] for entry in kept if isinstance(entry, dict) and "id" in entry and TypeAdapter(bool).validate_python(entry.get("enabled", True))
    ]

    if enabled_ids:
        replacement = enabled_ids[0]
    else:  # the app needs a camera to start, the user can set up another one then
        used = [entry["id"] for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str)]
        replacement = new_config_id(used, migration_seed="replacing-digicamcontrol")
        kept.append({"id": replacement, "description": "virtual camera", "backend_config": {"backend_type": "VirtualCamera"}})

    data = {**data, "group_backends": kept}
    for role in _ROLES:
        if data.get(f"backend_{role}_id") in removed_ids:
            data[f"backend_{role}_id"] = replacement

    logger.warning("digiCamControl is not supported anymore, its cameras were removed from the configuration. Please check the camera settings.")

    return data
