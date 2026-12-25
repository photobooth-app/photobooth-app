import logging
import sys
from glob import glob
from pathlib import Path

from fastapi import APIRouter, HTTPException, status

from ... import USERDATA_PATH
from ...services.backends import discover_cameras
from ...services.camera.driver import DiscoveredCamera
from ...services.config.file_suggestions import FONT_SUFFIXES, IMAGE_SUFFIXES
from ...services.config.groups.cameras import BACKEND_TYPES
from ...utils.enumerate import rclone_remotes, serial_ports
from ...utils.helper import filenames_sanitize

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/enumerate", tags=["admin", "enumerate"])


@router.get("/serialports")
def api_get_serial_ports() -> list[str]:
    return serial_ports()


@router.get("/cameras/{backend_type}")
def api_get_cameras(backend_type: str) -> list[DiscoveredCamera]:
    if backend_type not in BACKEND_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"there is no camera backend {backend_type}")

    return discover_cameras(backend_type)


@router.get("/userfiles")
def get_search(q: str = "") -> list[str]:
    search_pattern = f"*{q}*" if q else ""
    sanitized_input = filenames_sanitize(f"{USERDATA_PATH}**/{search_pattern}").relative_to(Path.cwd())

    return [result for result in sorted(glob(str(sanitized_input), recursive=True)) if Path(result).is_file()]


@router.get("/userfiles/images")
def get_images(q: str = "") -> list[str]:
    return [path for path in get_search(q) if Path(path).suffix.lower() in IMAGE_SUFFIXES]


@router.get("/userfiles/fonts")
def get_fonts(q: str = "") -> list[str]:
    return [path for path in get_search(q) if Path(path).suffix.lower() in FONT_SUFFIXES]


@router.get("/rclone_remotes")
def api_get_rclone_remotes() -> list[str]:
    remotes = [f"{r}:" for r in rclone_remotes()]
    return ["C:\\" if sys.platform == "win32" else "/"] + remotes
