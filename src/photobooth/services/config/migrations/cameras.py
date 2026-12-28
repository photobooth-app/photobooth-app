from typing import Any

from pydantic import TypeAdapter

from ..config_id import new_config_id
from ..groups.cameras import _DEFAULT_ID, _ROLES, GroupBackend

_LEGACY_ORIENTATIONS = {
    "5: 90°": "5: 90° mirrored",
    "6: 90° mirrored": "6: 90°",
    "7: 270°": "7: 270° mirrored",
    "8: 270° mirrored": "8: 270°",
}


def _migrate_webcam(config: dict) -> None:
    """The former V4L driver streamed the small resolution without further reduction."""
    config["backend_type"] = "WebcamPyav"
    fourcc = config.pop("pixel_format_fourcc", "MJPG")
    config["pixel_format"] = {"MJPG": "mjpeg", "YUYV": "yuyv422", "YU12": "yuv420p"}.get(fourcc, fourcc)
    switch = TypeAdapter(bool).validate_python(config.pop("switch_to_high_resolution_for_stills", True))
    for axis, small, large in (("width", 640, 1920), ("height", 480, 1080)):
        video = config.pop(f"CAM_RESOLUTION_{axis.upper()}", small)
        photo = config.pop(f"HIRES_CAM_RESOLUTION_{axis.upper()}", large)
        config[f"cam_resolution_{axis}"] = photo if switch else video
        config[f"video_resolution_{axis}"] = video if switch else 0
    config["preview_resolution_reduce_factor"] = 1
    config.pop("flush_number_frames_after_switch", None)


def _migrate_pi(config: dict) -> None:
    for old, new in (("CAPTURE_CAM", "cam"), ("PREVIEW_CAM", "video")):
        for axis in ("width", "height"):
            key = f"{old}_RESOLUTION_{axis.upper()}"
            if key in config:
                config.setdefault(f"{new}_resolution_{axis}", config.pop(key))

    if "LIVEVIEW_RESOLUTION_WIDTH" in config or "LIVEVIEW_RESOLUTION_HEIGHT" in config:
        # Legacy sizes were arbitrary. Choose the supported factor closest to both dimensions.
        width = int(config.get("video_resolution_width", 2304))
        height = int(config.get("video_resolution_height", 1296))
        target_w = int(config.pop("LIVEVIEW_RESOLUTION_WIDTH", 1152))
        target_h = int(config.pop("LIVEVIEW_RESOLUTION_HEIGHT", 648))
        factor = min((1, 2, 4, 8), key=lambda f: (width / f - target_w) ** 2 + (height / f - target_h) ** 2)
        config.setdefault("preview_resolution_reduce_factor", factor)


def migrate_cameras(data: Any) -> Any:
    data = migrate_indices(data)
    if not isinstance(data, dict) or not isinstance(data.get("group_backends"), list):
        return data

    migrated = []
    result = data.copy()
    for entry in data["group_backends"]:
        if isinstance(entry, dict) and isinstance(entry.get("backend_config"), dict):
            config = entry["backend_config"].copy()
            orientation = config.get("orientation")
            if isinstance(orientation, str) and orientation in _LEGACY_ORIENTATIONS:
                config["orientation"] = _LEGACY_ORIENTATIONS[orientation]

            backend = config.get("backend_type")
            if backend == "WebcamV4l":
                # The old FPS setting limited processing, not the camera's hardware rate.
                fps = config.pop("framerate", 15)
                if entry.get("id") == result.get("backend_video_id"):
                    result.setdefault("livestream_framerate", fps)
                _migrate_webcam(config)
            elif backend == "WebcamPyav" and "cam_framerate" in config:
                rate = config.pop("cam_framerate")
                config.setdefault("framerate_still_mode", rate)
                config.setdefault("framerate_video_mode", rate)
            elif backend == "Picamera2":
                _migrate_pi(config)
            entry = {**entry, "backend_config": config}
        migrated.append(entry)
    return {**result, "group_backends": migrated}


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
