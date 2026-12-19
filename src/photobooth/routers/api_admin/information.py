import logging

from fastapi import APIRouter, HTTPException, status

from ...container import container
from ...services.config.config_id import ConfigId

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/information", tags=["admin", "information"])


@router.get("/cntr/reset/{action_id}", status_code=status.HTTP_204_NO_CONTENT)  # it's cntr because statscounter is blocked by adblocker often
def api_get_statscounter_reset_action(action_id: ConfigId):
    """ """
    try:
        container.information_service.stats_counter_reset(action_id)
    except Exception as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"failed to reset stats, error {exc}") from exc


@router.get("/cntr/reset/", status_code=status.HTTP_204_NO_CONTENT)  # it's cntr because statscounter is blocked by adblocker often
def api_get_statscounter_reset_all():
    """ """
    try:
        container.information_service.stats_counter_reset_all()
    except Exception as exc:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"failed to reset stats, error {exc}") from exc
