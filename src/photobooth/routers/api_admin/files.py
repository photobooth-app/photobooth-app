import io
import logging
import os
import secrets
import shutil
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Body, Request, UploadFile, status
from fastapi.exceptions import HTTPException
from fastapi.responses import FileResponse, StreamingResponse

from ... import RECYCLE_PATH, _is_junction
from ...utils.helper import filenames_sanitize

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/files", tags=["admin", "files"])
# Routes without the bearer token dependency. A browser cannot send the token when it opens or downloads a URL itself,
# so access is granted by the unguessable, short-lived token in the link which only authenticated users can create.
public_router = APIRouter(prefix="/files", tags=["admin", "files"])

# links stay valid for some time (not single use), because browsers may request a file again, eg. to save a preview.
DOWNLOAD_LINK_TTL_SECONDS = 5 * 60

# file types the browser shows instead of saving. Everything else is downloaded. Do not add types that can execute scripts
# (html, svg, ...), because they would run in the context of the app.
PREVIEW_MEDIA_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".avif": "image/avif",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".pdf": "application/pdf",
    **dict.fromkeys([".txt", ".log", ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".csv", ".md", ".css"], "text/plain"),
}


@dataclass
class PathListItem:
    """ """

    name: str
    filepath: str
    is_dir: bool
    size: int


@dataclass
class DownloadLink:
    url: str


@dataclass
class DownloadRequest:
    paths: list[Path]
    as_zip: bool
    expires_at: float


download_requests: dict[str, DownloadRequest] = {}


class ZipStream(io.RawIOBase):
    """An unseekable stream for the ZipFile to write to,
    reference: https://github.com/pR0Ps/zipstream-ng
    """

    def __init__(self):
        self._buffer = bytearray()
        self._closed = False

    def close(self):
        self._closed = True

    def write(self, b):
        if self._closed:
            raise ValueError("Can't write to a closed stream")
        self._buffer += b
        return len(b)

    def readall(self):
        chunk = bytes(self._buffer)
        self._buffer.clear()
        return chunk


def iter_files(paths: list[Path]):
    for path in paths:
        if path.is_dir():
            files = [f for f in path.rglob("*")]  # walks also through subdirs to get all files

            for file in files:
                yield file.relative_to(Path.cwd())

        else:
            # is file
            yield path.relative_to(Path.cwd())


def read_file(path):
    with open(path, "rb") as fp:
        while True:
            buf = fp.read(1024 * 64)
            if not buf:
                break
            yield buf


def generate_zipstream(paths: list[Path]):
    try:
        stream = ZipStream()

        with zipfile.ZipFile(stream, mode="w", compression=zipfile.ZIP_STORED) as zf:
            for path in iter_files(paths):
                arcname = None  # path.absolute()
                zinfo = zipfile.ZipInfo.from_file(path, arcname)

                # Write data to the zip file then yield the stream content
                with zf.open(zinfo, mode="w") as fp:
                    if zinfo.is_dir():
                        continue
                    for buf in read_file(path):
                        fp.write(buf)
                        yield stream.readall()

        yield stream.readall()

    except Exception as exc:
        # the response already started, so no error status can be sent anymore. Raising aborts the connection, so the
        # browser reports a failed download instead of saving a broken ZIP file as if it was complete.
        logger.error(f"error creating the compressed data: {exc}", exc_info=exc)
        raise


def resolve_selected_paths(selected_paths: list[PathListItem]) -> list[Path]:
    try:
        paths = [filenames_sanitize(selected_path.filepath) for selected_path in selected_paths]
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"illegal file selected: {exc}") from exc

    # check if selected paths exist and raise error here, because during streaming there is no ability to
    # send an error status since output started already.
    for path in paths:
        if not path.exists():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"selected file not found {path}")

    return paths


def resolve_delete_path(filepath: str) -> Path:
    """Like filenames_sanitize, but a selected link is not resolved, so the link is removed instead of what it points to."""
    path = Path(filepath)
    link = filenames_sanitize(path.parent) / path.name

    if path.name != ".." and (link.is_symlink() or _is_junction(link)):
        return link

    return filenames_sanitize(path)


def create_download_link(request: Request, paths: list[Path], as_zip: bool) -> DownloadLink:
    now = time.monotonic()
    for token in [token for token, download in download_requests.items() if download.expires_at <= now]:
        del download_requests[token]

    token = secrets.token_urlsafe(32)
    download_requests[token] = DownloadRequest(paths, as_zip, now + DOWNLOAD_LINK_TTL_SECONDS)

    return DownloadLink(url=str(request.app.url_path_for("get_download", token=token)))


@router.get("/list/{dir:path}", response_model=list[PathListItem])
async def get_list(dir: str = "/"):
    """ """
    try:
        path = filenames_sanitize(dir).relative_to(Path.cwd())
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"failed to get file: {exc}") from exc
    if not path.is_dir():
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{dir} is not a file / does not exist!")

    output: list[PathListItem] = []

    folders = [f for f in sorted(path.iterdir()) if f.is_dir()]
    for f in folders:
        try:
            folder_size = sum(
                os.path.getsize(os.path.join(dirpath, filename)) for dirpath, dirnames, filenames in os.walk(f) for filename in filenames
            )
            output.append(PathListItem(f.name, f.as_posix(), f.is_dir(), folder_size))
        except Exception as exc:
            logger.warning(f"skipped folder {f.name}, due to error: {exc}")

    files = [f for f in sorted(path.iterdir()) if f.is_file()]
    for f in files:
        try:
            output.append(PathListItem(f.name, f.as_posix(), f.is_dir(), f.stat().st_size))
        except Exception as exc:
            logger.warning(f"skipped file {f.name}, due to error: {exc}")

    return output


@router.get("/file/{file:path}")
async def get_file(file: str = ""):
    """ """
    try:
        logger.info(file)
        path = filenames_sanitize(file)
        logger.info(path)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"failed to get file: {exc}") from exc
    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{file} is not a file/does not exist!")

    return FileResponse(path, filename=path.name)


@router.post("/file/upload", status_code=status.HTTP_201_CREATED)
def create_upload_file(upload_target_folder: Annotated[str, Body()], uploaded_files: list[UploadFile]):
    logger.info(f"file upload started, upload to folder '{upload_target_folder}'")

    # check for files uploaded
    if not uploaded_files:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "no files uploaded")

    # check target directory
    try:
        upload_target_folder_path = filenames_sanitize(upload_target_folder)
        if not upload_target_folder_path.is_dir():
            raise ValueError(f"{upload_target_folder_path=} is no directory / does not exist")

    except Exception as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{upload_target_folder=} does not exist or is no folder! {exc}") from exc

    # the filename is sent by the client, so it must not lead out of the target folder. Check all before writing any.
    try:
        file_locations = [filenames_sanitize(file.filename or "", basepath=upload_target_folder_path) for file in uploaded_files]
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"illegal filename: {exc}") from exc

    try:
        for uploaded_file, file_location in zip(uploaded_files, file_locations, strict=True):
            with open(file_location, "wb+") as file_object:
                shutil.copyfileobj(uploaded_file.file, file_object)

            logger.info(f"file {uploaded_file.filename} stored successfully in {upload_target_folder_path}")

    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(500, f"upload failed: {exc}") from exc

    return {"uploaded_files": [file.filename for file in uploaded_files]}


@router.post("/folder/new", status_code=status.HTTP_201_CREATED)
async def post_folder_new(new_folder_name: Annotated[str, Body()]):
    """need to provide full path starting from CWD."""

    logger.info(f"post_folder_new requested, {new_folder_name=}")

    if not new_folder_name:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "no new_folder_name given")

    new_path = None

    try:
        new_path = filenames_sanitize(new_folder_name)
        new_path.mkdir(exist_ok=False, parents=True)
        logger.debug(f"folder {new_path=} created")
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"failed to create folder: {new_folder_name}") from exc
    except FileExistsError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, f"folder {new_path} already exists!") from exc
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(500, f"folder creation failed: {exc}") from exc


@router.post("/delete", status_code=status.HTTP_204_NO_CONTENT)
async def post_delete(selected_paths: list[PathListItem]):
    """ """
    try:
        filenames_to_process = [resolve_delete_path(selected_path.filepath) for selected_path in selected_paths]
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"illegal file selected: {exc}") from exc
    logger.info(f"request delete, {filenames_to_process=}")

    try:
        for path in filenames_to_process:
            # filter main data dir.
            if path == Path.cwd():
                logger.warning("delete cwd skipped, need to explicit select all items to clear data dir")
                continue

            # links are only removed, never followed: userdata/demoassets points into the installed package.
            if _is_junction(path):
                logger.info(f"delete link {path}")
                path.rmdir()
            elif path.is_dir() and not path.is_symlink():
                logger.info(f"delete {path} recursively")
                shutil.rmtree(path)  # does not follow links inside the folder
            else:
                logger.info(f"delete {path}")
                path.unlink()

    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(500, f"deleting failed: {exc}") from exc


@router.post("/download/file")
async def post_download_file(request: Request, selected_path: PathListItem) -> DownloadLink:
    """Create a link to download or preview a single file."""
    paths = resolve_selected_paths([selected_path])
    if not paths[0].is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"{selected_path.filepath} is not a file/does not exist!")

    return create_download_link(request, paths, as_zip=False)


@router.post("/download/zip")
async def post_download_zip(request: Request, selected_paths: list[PathListItem]) -> DownloadLink:
    """Create a link to download the selected files and folders as ZIP archive."""
    paths = resolve_selected_paths(selected_paths)
    logger.info(f"requested zip, {paths=}")

    return create_download_link(request, paths, as_zip=True)


@public_router.get("/download/{token}")
def get_download(token: str):
    """Serve the file(s) of a previously created download link."""
    download = download_requests.get(token)
    if download is None or download.expires_at <= time.monotonic():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "download link invalid or expired")
    if not all(path.exists() for path in download.paths):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file does not exist anymore")

    if download.as_zip:
        zip_filename = f"photobooth_archive_{datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')}.zip"

        return StreamingResponse(
            generate_zipstream(download.paths),
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename={zip_filename}"},
        )

    path = download.paths[0]
    preview_media_type = PREVIEW_MEDIA_TYPES.get(path.suffix.lower())

    return FileResponse(
        path,
        filename=path.name,
        media_type=preview_media_type,
        content_disposition_type="inline" if preview_media_type else "attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


@router.get("/clearrecycledir", status_code=status.HTTP_204_NO_CONTENT)
def api_clearrecycledir():
    """Warning: deletes all files permanently without any further confirmation

    Raises:
        HTTPException: _description_
    """

    try:
        for file in Path(f"{RECYCLE_PATH}").glob("*.*"):
            os.remove(file)

    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(500, f"clearing recycle directory failed, error: {exc}") from exc
