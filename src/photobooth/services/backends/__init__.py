"""The camera drivers. Each is imported only if needed, their libraries are not available on every platform."""

import logging
from importlib import import_module
from threading import Lock
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ..camera.driver import CameraDriver, DiscoveredCamera

logger = logging.getLogger(__name__)

_discover_lock = Lock()


def load_driver(backend_type: str) -> "type[CameraDriver]":
    module = import_module(f".{backend_type.lower()}", package=__name__)

    return getattr(module, f"{backend_type}Driver")


def discover_cameras(backend_type: str) -> "list[DiscoveredCamera]":
    """Suggestions for the settings. Empty if none can be found, so entering the camera by hand still works."""
    with _discover_lock:  # one at a time, some libraries scan the whole bus
        try:
            cameras = load_driver(backend_type).discover()
        except ImportError as exc:
            logger.info(f"cannot search for cameras of {backend_type}, it is not available: {exc}")
            return []
        except Exception as exc:
            logger.warning(f"error searching for cameras of {backend_type}: {exc}")
            return []

    logger.info(f"found cameras for {backend_type}: {[camera.label for camera in cameras]}")

    return cameras
