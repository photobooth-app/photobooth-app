import asyncio
import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, WebSocket, status
from fastapi.responses import FileResponse, StreamingResponse
from starlette.websockets import WebSocketDisconnect

from ...appconfig import appconfig
from ...container import container
from ...services.camera.driver import Mode
from ...services.camera.framehub import Frame
from ...services.config.config_id import ConfigId
from ...services.sse import sse_service
from ...services.sse.sse_ import SseEventTranslateableFrontendNotification
from ...utils.exceptions import BackendNotRunning, CameraBusy, CameraUnavailable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/aquisition", tags=["aquisition"])


def _require_camera(backend_id: ConfigId):
    try:
        container.acquisition_service.get_camera(backend_id)
    except KeyError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown or inactive camera backend") from None


@router.websocket("/stream")
async def websocket_endpoint(websocket: WebSocket, backend_id: ConfigId | None = None, index_subdevice: int | None = None):
    retries = 3

    if not appconfig.cameras.enable_livestream:
        await websocket.close(code=1008, reason="preview not enabled")
        return

    if "index_device" in websocket.query_params:
        await websocket.close(code=1008, reason="Use backend_id instead of index_device")
        return
    if backend_id is not None:
        try:
            container.acquisition_service.get_camera(backend_id)
        except KeyError:
            await websocket.close(code=1008, reason="Unknown or inactive camera backend")
            return
    await websocket.accept()

    last_frame: Frame | None = None

    async def acquire_frame_with_retries() -> bytes | None:
        nonlocal last_frame

        interrupted = True
        while interrupted:
            timed_out = False

            for attempt in range(retries):
                try:
                    last_frame = await container.acquisition_service.next_frame(
                        backend_id, index_subdevice, after=last_frame.seq if last_frame else None
                    )
                    return last_frame.data  # success
                except TimeoutError:  # backend timeout (mode switching, ...)
                    logger.debug(f"camera livestream timeout ({attempt + 1}/{retries})")
                    timed_out = True
                    continue  # retry
                except BackendNotRunning:
                    logger.info("backend stopped, closing stream")
                    await websocket.close(code=1001, reason="backend stopped")
                    return None
                except Exception as exc:
                    logger.error(exc)
                    continue  # retry, but likely to fail and then exhaust the retry loop crit

            # a still capture, mode switch or reconnect stops the live view for a while. keep the stream alive instead of
            # closing the connection, the stream continues as soon as the camera delivers frames again.
            interrupted = container.acquisition_service.is_interrupted(backend_id)
            if interrupted and last_frame:
                return last_frame.data  # still shown meanwhile

            # opened during the interruption: there is nothing to show yet, so wait on. Other errors return immediately, no need to repeat them.
            interrupted = interrupted and timed_out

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
            return


@router.get("/stream.mjpg")
def video_stream(request: Request, backend_id: ConfigId | None = None, index_subdevice: int | None = None):
    if not appconfig.cameras.enable_livestream:
        raise HTTPException(status.HTTP_405_METHOD_NOT_ALLOWED, "preview not enabled")

    if "index_device" in request.query_params:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Use backend_id instead of index_device")
    if backend_id is not None:
        _require_camera(backend_id)

    async def gen_multipart():
        last_seq: int | None = None

        while True:
            try:
                frame = await container.acquisition_service.next_frame(backend_id, index_subdevice, after=last_seq)
                last_seq = frame.seq
                yield (b"--frame\r\nContent-Type: image/jpeg\r\n\r\n" + frame.data + b"\r\n\r\n")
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


def _capture_error(exc: Exception) -> HTTPException:
    if isinstance(exc, (CameraBusy, CameraUnavailable)):
        logger.warning(exc)  # expected situations, no traceback needed
    else:
        logger.exception(exc)

    if isinstance(exc, CameraBusy):
        code = status.HTTP_409_CONFLICT
    elif isinstance(exc, CameraUnavailable):
        code = status.HTTP_503_SERVICE_UNAVAILABLE
    else:
        code = status.HTTP_500_INTERNAL_SERVER_ERROR

    return HTTPException(status_code=code, detail=f"something went wrong, Exception: {exc}")


@router.get("/still")
async def api_still_get():
    try:
        file = await container.acquisition_service.capture_still()
        return FileResponse(file, filename=file.name)
    except Exception as exc:
        raise _capture_error(exc) from exc


@router.get("/multicam")
async def api_multicam_get() -> list[Path]:
    try:
        return await container.acquisition_service.capture_multicam()
    except Exception as exc:
        raise _capture_error(exc) from exc


@router.get("/mode/{backend_id}/{mode}", status_code=status.HTTP_202_ACCEPTED)
def api_cmd_aquisition_capturemode_get(backend_id: ConfigId, mode: Literal["capture", "video", "standby"]):
    """set backends to preview or capture mode (usually automatically switched as needed by processingservice)"""
    _require_camera(backend_id)
    modes = {"capture": Mode.STILL, "video": Mode.PREVIEW, "standby": Mode.STANDBY}
    container.acquisition_service.request_mode(backend_id, modes[mode])
