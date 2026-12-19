import asyncio
import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, status
from fastapi.responses import FileResponse, StreamingResponse
from starlette.websockets import WebSocketDisconnect

from ...appconfig import appconfig
from ...container import container
from ...services.config.config_id import ConfigId
from ...services.sse import sse_service
from ...services.sse.sse_ import SseEventTranslateableFrontendNotification
from ...utils.exceptions import BackendNotRunning
from ...utils.helper import filenames_sanitize

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/aquisition", tags=["aquisition"])


def _require_backend(backend_id: ConfigId):
    try:
        return container.acquisition_service.get_backend(backend_id)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown or inactive camera backend") from None


@router.websocket("/stream")
async def websocket_endpoint(websocket: WebSocket, backend_id: ConfigId | None = None, index_subdevice: int = 0):
    retries = 3

    if not appconfig.cameras.enable_livestream:
        raise HTTPException(status.HTTP_405_METHOD_NOT_ALLOWED, "preview not enabled")

    if "index_device" in websocket.query_params:
        await websocket.close(code=1008, reason="Use backend_id instead of index_device")
        return
    if backend_id is not None:
        _require_backend(backend_id)
    await websocket.accept()

    last_frame: bytes | None = None

    def backend_busy() -> bool:
        """true while the backend is capturing a still or switching modes, so missing preview frames are expected"""
        try:
            service = container.acquisition_service
            backend = service._video_backend if backend_id is None else service.get_backend(backend_id)
            return backend._mode_machine.is_mode_change_pending or backend._mode_machine.active_mode == "still"
        except Exception:
            return False

    async def acquire_frame_with_retries() -> bytes | None:
        nonlocal last_frame
        jpeg_bytes: bytes | None = None

        for attempt in range(retries):
            try:
                jpeg_bytes = await asyncio.to_thread(container.acquisition_service.wait_for_lores_image, backend_id, index_subdevice)
                last_frame = jpeg_bytes
                return jpeg_bytes  # success
            except TimeoutError:  # backend timeout (mode switching, ...)
                logger.debug(f"camera livestream timeout ({attempt + 1}/{retries})")
                continue  # retry
            except BackendNotRunning:
                logger.info("backend stopped, closing stream")
                await websocket.close(code=1001, reason="backend stopped")
                return None
            except Exception as exc:
                logger.error(exc)
                continue  # retry, but likely to fail and then exhaust the retry loop crit

        if last_frame is not None and backend_busy():
            # a still capture or mode switch blocks the live view for a few seconds. keep the stream alive and
            # show the last frame instead of closing the connection, the stream continues as soon as the camera delivers frames again.
            return last_frame

        if jpeg_bytes is None:
            logger.error("failed to get frame after max retries, closing stream")
            sse_service.dispatch_event(SseEventTranslateableFrontendNotification(color="negative", message_key="acquisition.stream_error"))
            await websocket.close(code=1011, reason="camera failed")
            return None

    # --- send first frame immediately after connect ---
    first_frame = await acquire_frame_with_retries()
    if first_frame is None:
        # acquire_frame_with_retries already closed + logged
        return

    try:
        await websocket.send_bytes(first_frame)
    except WebSocketDisconnect:
        logger.debug("client disconnected while sending first frame")
        return
    except Exception as exc:
        logger.info(f"error sending first frame: {exc}")
        await websocket.close(code=1011, reason="send failed")
        return

    # --- normal ready → acquire → send loop ---
    while True:
        # wait for ready
        try:
            msg = await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
            if msg != "ready":
                logger.warning(f"invalid message from client: {msg}")
                continue
        except WebSocketDisconnect:
            logger.debug("client disconnected while waiting for ready signal")
            return
        except TimeoutError:
            logger.debug("timed out while waiting for the ready signal from the client, continue waiting...")
            continue
        except BackendNotRunning:
            logger.info("backend stopped, closing stream")
            await websocket.close(code=1001, reason="backend stopped")
            return

        # acquire next frame with same retry semantics
        jpeg_bytes = await acquire_frame_with_retries()
        if jpeg_bytes is None:
            # helper already closed + logged
            return

        # send frame
        try:
            await websocket.send_bytes(jpeg_bytes)
        except WebSocketDisconnect:
            logger.debug("client disconnected while sending a frame")
            return
        except Exception as exc:
            logger.info(f"error sending data: {exc}")
            await websocket.close(code=1011, reason="send failed")


@router.get("/stream.mjpg")
def video_stream(request: Request, backend_id: ConfigId | None = None, index_subdevice: int = 0):
    if not appconfig.cameras.enable_livestream:
        raise HTTPException(status.HTTP_405_METHOD_NOT_ALLOWED, "preview not enabled")

    if "index_device" in request.query_params:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Use backend_id instead of index_device")
    if backend_id is not None:
        _require_backend(backend_id)

    def gen_multipart():

        while True:
            try:
                jpeg_bytes = container.acquisition_service.wait_for_lores_image(backend_id, index_subdevice)
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + jpeg_bytes + b"\r\n\r\n")
            except TimeoutError:
                # a timeouterror can occur during mode switches of the backend - the frontend will just wait for another frame
                continue
            except BackendNotRunning:
                logger.info("stop streaming because backend is not running")
                break
            except Exception as exc:
                logger.warning(exc)
                sse_service.dispatch_event(SseEventTranslateableFrontendNotification(color="negative", message_key="acquisition.stream_error"))

                break

    try:
        headers = {"Age": "0", "Cache-Control": "no-cache, private", "Pragma": "no-cache"}
        return StreamingResponse(content=gen_multipart(), headers=headers, media_type="multipart/x-mixed-replace; boundary=frame")
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, f"preview failed: {exc}") from exc


@router.get("/still")
def api_still_get():
    try:
        file = container.acquisition_service.wait_for_still_file()
        return FileResponse(file, filename=file.name)
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"something went wrong, Exception: {exc}") from exc


@router.get("/multicam")
def api_multicam_get() -> list[Path]:
    try:
        return container.acquisition_service.wait_for_multicam_files()
    except Exception as exc:
        logger.exception(exc)
        raise HTTPException(status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, detail=f"something went wrong, Exception: {exc}") from exc


@router.get("/multicam/{file_path:path}")
def api_multicam_loadfile_get(file_path: Path):
    filepath_sanitized = filenames_sanitize(file_path)
    return FileResponse(filepath_sanitized, filename=filepath_sanitized.name)  # cannot catch exceptions here since async internally.


@router.get("/mode/{backend_id}/{mode}", status_code=status.HTTP_202_ACCEPTED)
def api_cmd_aquisition_capturemode_get(backend_id: ConfigId, mode: Literal["capture", "video", "standby"]):
    """set backends to preview or capture mode (usually automatically switched as needed by processingservice)"""
    backend = _require_backend(backend_id)
    if mode == "capture":
        backend._mode_machine.request_still()
    elif mode == "video":
        backend._mode_machine.request_video()
    elif mode == "standby":
        backend._mode_machine.request_standby()
