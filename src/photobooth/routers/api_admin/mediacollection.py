import logging

from fastapi import APIRouter, HTTPException

from ...container import container

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/mediacollection", tags=["admin", "mediacollection"])


@router.delete("/")
def api_gallery_delete_all():
    try:
        container.mediacollection_service.clear_all()
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(500, f"deleting all media items failed: {exc}") from exc

    return {"ok": True}
