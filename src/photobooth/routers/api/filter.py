import io
import logging
from uuid import UUID

from fastapi import APIRouter, HTTPException, Response, status

from ...appconfig import appconfig
from ...container import container
from ...services.config.groups.actions import SingleImageProcessing
from ...services.mediaprocessing.processes import process_image_inner, process_phase1images
from ...services.mediaprocessing.steps.image import get_plugin_userselectable_filters, is_filter_available
from ...utils.exceptions import PipelineError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/filter", tags=["filter"])


@router.get("/")
def api_get_userselectable_filters():
    try:
        plugin_results: list[str] = [e[1] for e in get_plugin_userselectable_filters()]

    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error getting selected filters: {exc}") from exc

    return plugin_results


def _require_available_filter(filter_id: str) -> None:
    # Explicit gallery requests must never replace a photo with an unfiltered version.
    if not is_filter_available(filter_id):
        raise HTTPException(status_code=status.HTTP_406_NOT_ACCEPTABLE, detail=f"Filter not available: {filter_id}")


@router.get("/{mediaitem_id}", response_class=Response)
def api_get_preview_image_filtered(mediaitem_id: UUID, filter: str):
    _require_available_filter(filter)

    try:
        mediaitem = container.mediacollection_service.get_item(item_id=mediaitem_id)
        thumbnail = container.mediacollection_service.cache.get_cached_repr(item=mediaitem, dimension="thumbnail", processed=False)

        # along with mediaitem the config was stored. cast it back to original pydantic type, update filter and forward to processing
        # all other pipeline-steps need to be disabled here for fast preview. false is default so no need to set here.
        config = SingleImageProcessing.model_validate({"image_filter": filter})

        manipulated_image = process_image_inner(file_in=thumbnail.filepath, config=config, preview=True)

        buffer_preview_pipeline_applied = io.BytesIO()
        manipulated_image.save(
            buffer_preview_pipeline_applied, format="jpeg", quality=appconfig.mediaprocessing.display_image_quality, optimize=False
        )

        return Response(
            content=buffer_preview_pipeline_applied.getvalue(),
            media_type="image/jpeg",
            headers={"Cache-Control": "max-age=3600"},  # cache for 60mins in browser to avoid recomputing every time
        )

    except FileNotFoundError as exc:
        # either db_get_image_by_id or open both raise FileNotFoundErrors if file/db entry not found
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{mediaitem_id=} cannot be found. {exc}") from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_406_NOT_ACCEPTABLE, detail=f"Filter cannot be previewed for {mediaitem_id=}: {exc}") from exc
    except PipelineError as exc:
        logger.error(f"apply pilgram_stage failed, reason: {exc}.")
        raise HTTPException(status_code=status.HTTP_406_NOT_ACCEPTABLE, detail=f"{filter=} cannot be found. {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error creating filtered preview: {exc}") from exc


@router.patch("/{mediaitem_id}")
def api_applyfilter(mediaitem_id: UUID, filter: str):
    _require_available_filter(filter)
    try:
        mediaitem = container.mediacollection_service.get_item(item_id=mediaitem_id)

        # along with mediaitem the config was stored. cast it back to original pydantic type.
        # update filter before validating so if there is a filter applied that is not avail any more,
        # ther eis no validation error and just proceeded with the new filter.
        _config = SingleImageProcessing.model_validate(mediaitem.pipeline_config | {"image_filter": filter})
        mediaitem.pipeline_config = _config.model_dump(mode="json")  # if config is updated, it is automatically persisted to disk

        mediaitem_cached_repr_full = container.mediacollection_service.cache.get_cached_repr(
            item=mediaitem,
            dimension="full",
            processed=False,
        )

        process_phase1images(mediaitem_cached_repr_full.filepath, mediaitem)

        # update at last in db after processing is finished because in that moment the clients get their sseUpdate notification and cache is busted
        container.mediacollection_service.update_item(mediaitem)
    except Exception as exc:
        logger.error(f"apply pipeline failed, reason: {exc}", exc_info=exc)
        raise HTTPException(status_code=status.HTTP_406_NOT_ACCEPTABLE, detail=f"apply pipeline failed, reason: {exc}.") from exc
