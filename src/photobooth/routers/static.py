import logging
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from .. import USERDATA_PATH

logger = logging.getLogger(__name__)
static_router = APIRouter(tags=["static"])


class ImmutableStaticFiles(StaticFiles):
    """for files having a content hash in their name: a changed file gets a new name, so browsers never need to ask again"""

    def file_response(self, *args, **kwargs) -> Response:
        response = super().file_response(*args, **kwargs)
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


@static_router.get("/private.css")
def ui_private_css():
    """
    if private.css exists return the file content, otherwise send empty response to avoid 404
    """
    path = Path(USERDATA_PATH, "private.css")
    headers = {"Cache-Control": "no-store, no-cache, must-revalidate"}
    if not path.is_file():
        return Response("/* placeholder. create private.css in userdata folder to customize css */", headers=headers)
    else:
        return FileResponse(path=path, headers=headers)


@static_router.get("/")
def index():
    """Serve index.html with forced revalidation (ETag checked every time)."""
    headers = {"Cache-Control": "no-cache"}
    return FileResponse(path=Path(__file__).parent.parent.parent.joinpath("web/frontend", "index.html").resolve(), headers=headers)
