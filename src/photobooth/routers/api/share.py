import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, status

from ...appconfig import appconfig
from ...container import container
from ...database.models import Mediaitem
from ...plugins import pm as pluggy_pm
from ...services.config.action_ids import UnknownActionError
from ...services.config.config_id import ConfigId
from ...utils.exceptions import ShareCommandError, ShareParameterError, WrongMediaTypeError
from ...utils.linkcheck import filter_reachable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/share", tags=["share"])


def _share(mediaitem: Mediaitem, action_id: ConfigId, parameters: dict[str, str] | None):
    try:
        container.share_service.share(mediaitem, action_id, parameters)
    except UnknownActionError as exc:
        raise HTTPException(status_code=404, detail="Unknown action ID") from exc
    except ShareParameterError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    except ShareCommandError as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail="Share command failed.") from exc
    except (BlockingIOError, ConnectionRefusedError, WrongMediaTypeError):
        pass  # informed by sepearate sse event
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Something went wrong, Exception: {exc}") from exc


@router.post("/actions/latest/{action_id}")
def api_share_latest(action_id: ConfigId, parameters: dict[str, str] | None = None):
    try:
        latest_mediaitem = container.mediacollection_service.get_item_latest()
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File not found: {exc}") from exc

    _share(latest_mediaitem, action_id, parameters)


@router.post("/actions/{mediaitem_id}/{action_id}")
def api_share_item_id(mediaitem_id: UUID, action_id: ConfigId, parameters: dict[str, str] | None = None):
    try:
        requested_mediaitem = container.mediacollection_service.get_item(mediaitem_id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File not found: {exc}") from exc
    _share(requested_mediaitem, action_id, parameters)


@router.get("/download/{id}")
def api_download_item_id_get_sharelinks(id: UUID):  # -> list[str]:
    try:
        requested_mediaitem = container.mediacollection_service.get_item(id)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"File not found: {exc}") from exc

    pluggy_links = pluggy_pm.hook.get_share_links(
        filepath_local=requested_mediaitem.processed,
        identifier=requested_mediaitem.id,
        revision=requested_mediaitem.revision,
    )
    pluggy_links_flatten = [x for xs in pluggy_links for x in xs]

    if appconfig.share.check_link_connection:
        pluggy_links_flatten = filter_reachable(pluggy_links_flatten, appconfig.share.check_link_timeout)

    return pluggy_links_flatten
