"""Example 2nd-level subpackage."""

from fastapi import APIRouter, Depends

from ..auth_dependencies_bearer import get_current_active_user
from . import audio_delay_calibration, auth, config, debug, enumerate, files, information, layout_preview, mediacollection, multicamera, share, system

__all__ = [
    "audio_delay_calibration",
    "auth",
    "config",  # refers to the 'config.py' file
    "debug",
    "enumerate",
    "files",
    "information",
    "layout_preview",
    "mediacollection",
    "multicamera",
    "share",
    "system",
]

router = APIRouter(prefix="/api/admin")
router.include_router(auth.router)
router.include_router(audio_delay_calibration.router, dependencies=[Depends(get_current_active_user)])
router.include_router(config.router, dependencies=[Depends(get_current_active_user)])
router.include_router(debug.router, dependencies=[Depends(get_current_active_user)])
router.include_router(enumerate.router, dependencies=[Depends(get_current_active_user)])
router.include_router(files.router, dependencies=[Depends(get_current_active_user)])
router.include_router(files.public_router)  # authorized by short-lived token in the url
router.include_router(information.router, dependencies=[Depends(get_current_active_user)])
router.include_router(mediacollection.router, dependencies=[Depends(get_current_active_user)])
router.include_router(multicamera.router, dependencies=[Depends(get_current_active_user)])
router.include_router(share.router, dependencies=[Depends(get_current_active_user)])
router.include_router(system.router, dependencies=[Depends(get_current_active_user)])
router.include_router(layout_preview.router, dependencies=[Depends(get_current_active_user)])
