import logging
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response, status
from fastapi.responses import FileResponse
from PIL import Image, ImageOps

from ...appconfig import appconfig
from ...container import container
from ...utils.exceptions import UserInputNotRequestedError
from ...utils.media_resizer import draft_to_scale, get_pil_resampling, resize

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/processing", tags=["processing"])


@router.get("/approval/{capture_id}", response_class=Response)
def api_get_approval_image(capture_id: UUID, background_tasks: BackgroundTasks):
    try:
        capture = container.processing_service.get_capture(capture_id)

        filepath_in = capture.filepath
        with NamedTemporaryFile(mode="wb", delete=False, dir="tmp", prefix="approval_img_", suffix=filepath_in.suffix) as tmp:
            filepath_out = Path(tmp.name)

        try:
            config = appconfig.mediaprocessing
            if capture.target_height and capture.target_width:
                with Image.open(filepath_in) as src_img:
                    size = (capture.target_width, capture.target_height)
                    draft_to_scale(src_img, max(size[0] / src_img.width, size[1] / src_img.height))  # still covers the size
                    img = ImageOps.fit(src_img, size, method=get_pil_resampling(config.display_resampling_method))
                    img.save(filepath_out, quality=config.display_image_quality)
            else:
                resize(
                    filepath_in,
                    filepath_out,
                    config.preview_still_length,
                    resampling=config.display_resampling_method,
                    quality=config.display_image_quality,
                )
        except Exception:
            filepath_out.unlink(missing_ok=True)
            raise

        background_tasks.add_task(lambda path: path.unlink(missing_ok=True), filepath_out)

        return FileResponse(filepath_out)

    except FileNotFoundError as exc:
        # either db_get_image_by_id or open both raise FileNotFoundErrors if file/db entry not found
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{capture_id=} cannot be found. {exc}") from exc
    except Exception as exc:
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"Error preview: {exc}") from exc


@router.get("/next")
@router.get("/confirm")
def api_cmd_confirm_get():
    try:
        container.processing_service.continue_process()
        return "OK"
    except UserInputNotRequestedError as exc:
        # expected if for example a button is pressed twice or the job continued on timeout already
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        # other errors
        logger.critical(exc)
        raise HTTPException(status_code=500, detail=f"something went wrong, Exception: {exc}") from exc


@router.get("/reject")
def api_cmd_reject_get():
    try:
        container.processing_service.reject_capture()
        return "OK"
    except UserInputNotRequestedError as exc:
        # expected if for example a button is pressed twice or the job continued on timeout already
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        # other errors
        logger.critical(exc)
        raise HTTPException(status_code=500, detail=f"something went wrong, Exception: {exc}") from exc


@router.get("/abort")
def api_cmd_abort_get():
    try:
        container.processing_service.abort_process()
        return "OK"
    except UserInputNotRequestedError as exc:
        # expected if for example a button is pressed twice or the job continued on timeout already
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except Exception as exc:
        # other errors
        logger.critical(exc)
        raise HTTPException(status_code=500, detail=f"something went wrong, Exception: {exc}") from exc
