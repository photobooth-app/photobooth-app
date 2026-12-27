import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.staticfiles import StaticFiles

from .. import DEMOASSETS_PATH, USERDATA_PATH
from ..utils.helper import filenames_sanitize

logger = logging.getLogger(__name__)
userdata_router = APIRouter(prefix="/userdata", tags=["userdata"])

# FileResponse alone always sends the whole file, StaticFiles also answers with 304 if the browser has it already.
_static_files = StaticFiles(check_dir=False)


@userdata_router.get("/{filepath:path}")
def api_get_userfiles(filepath: str, request: Request):
    try:
        if filepath == "demoassets" or filepath.startswith("demoassets/"):
            file_out = filenames_sanitize(filepath.removeprefix("demoassets/"), DEMOASSETS_PATH)
        else:
            file_out = filenames_sanitize(filepath, Path(USERDATA_PATH))

        if not file_out.is_file():
            raise FileNotFoundError(f"{filepath} not found")

        response = _static_files.file_response(file_out, file_out.stat(), request.scope)
        # the operator can replace a file and keep its name, so the browser has to ask every time before using its copy
        response.headers["Cache-Control"] = "no-cache"
        return response
    except FileNotFoundError as exc:
        logger.warning(f"cannot find {filepath}", exc_info=exc)
        raise HTTPException(status_code=404, detail=f"cannot find {filepath}") from exc
    except ValueError as exc:
        logger.warning(f"illegal file requested: {filepath}", exc_info=exc)
        raise HTTPException(status_code=400, detail=f"illegal file requested: {filepath}") from exc
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(status_code=500, detail=f"something went wrong, Exception: {exc}") from exc
