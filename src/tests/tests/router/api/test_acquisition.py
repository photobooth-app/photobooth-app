import asyncio
import io
import logging
from unittest import mock
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from photobooth.appconfig import appconfig
from photobooth.container import container
from photobooth.services.acquisition import AcquisitionService
from photobooth.services.camera.framehub import Frame
from photobooth.services.camera.session import CameraSession
from photobooth.services.sse.sse_ import SseEventTranslateableFrontendNotification
from photobooth.utils.exceptions import BackendNotRunning, CameraBusy, CameraUnavailable

from ...util import wait_until

logger = logging.getLogger(name=None)
DUMMY_JPEG = b"\xff\xd8" + b"\x00" * 200 + b"\xff\xd9"
DUMMY_FRAME = Frame(DUMMY_JPEG, seq=1, timestamp=0.0)


def capture(client: TestClient):
    response = client.get("/aquisition/still")
    try:
        with Image.open(io.BytesIO(response.content)) as img:
            img.verify()
    except Exception as exc:
        raise AssertionError(f"backend did not return valid image bytes, {exc}") from exc

    assert response.status_code == 200


def test_aquire_still_capturemode(client: TestClient):
    response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/capture")
    assert response.status_code == 202

    response = client.get("/aquisition/still")
    assert response.status_code == 200


@pytest.mark.parametrize(
    ("error", "status_code"),
    [(Exception("mock error"), 500), (CameraBusy("taking a photo already"), 409), (CameraUnavailable("not connected"), 503)],
)
def test_aquire_still_exception(client: TestClient, error: Exception, status_code: int):
    with patch.object(AcquisitionService, "capture_still", side_effect=error):
        response = client.get("/aquisition/still")
        assert response.status_code == status_code
        assert "detail" in response.json()


def test_aquire_multiple_withmodechange(client: TestClient):
    camera = container.acquisition_service.get_camera(appconfig.cameras.backend_stills_id)
    assert isinstance(camera, CameraSession)

    for _i in range(4):
        response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/capture")
        assert response.status_code == 202

        # virtual countdown, long enough to change the mode
        assert wait_until(lambda: camera.stats().mode == "still", timeout=5)

        capture(client)

        response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/video")
        assert response.status_code == 202


def test_aquire_multiple_nomodechange(client: TestClient):
    for _i in range(0, 4):
        capture(client)


def test_invalid_test_all_modes(client: TestClient):
    response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/capture")
    assert response.is_success
    response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/video")
    assert response.is_success
    response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/standby")
    assert response.is_success


def test_invalid_modechange(client: TestClient):
    response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/invalidmode")
    assert response.status_code == 422


@patch(
    "photobooth.services.acquisition.AcquisitionService.next_frame",
    side_effect=[DUMMY_FRAME, BackendNotRunning("simulate backend stop")],
)
def test_mjpeg_stream_uses_configured_video_backend(mock_gen_stream, client: TestClient):
    """Without backend_id the stream must use the configured video backend."""
    response = client.get("/aquisition/stream.mjpg")
    assert response.status_code == 200
    # consume the generator so the mocked call actually happens
    _ = response.content

    mock_gen_stream.assert_called_with(None, None, after=DUMMY_FRAME.seq)


@patch(
    "photobooth.services.acquisition.AcquisitionService.next_frame",
    side_effect=[DUMMY_FRAME, BackendNotRunning("simulate backend stop")],
)
def test_mjpeg_stream(mock_gen_stream, client: TestClient):
    response = client.get("/aquisition/stream.mjpg")
    assert response.status_code == 200

    # The response is multipart, so content will include headers + JPEG
    body = response.content
    # Extract JPEG markers
    start = body.find(b"\xff\xd8")
    end = body.find(b"\xff\xd9", start) + 2
    frame = body[start:end]

    assert frame.startswith(b"\xff\xd8")
    assert frame.endswith(b"\xff\xd9")
    assert len(frame) > 100


@pytest.mark.asyncio
@patch(
    "photobooth.services.acquisition.AcquisitionService.next_frame",
    side_effect=[DUMMY_FRAME],
)
async def test_websocket_stream_stall_if_no_ready_from_client(mock_gen_stream, client: TestClient):

    with client.websocket_connect("ws://test/api/aquisition/stream") as websocket:
        # if there is no "ready" sent from client, it will not deliver a frame and receivebytes should timeout

        # first is sent, second will timeout because we did not send the ready signal.
        await asyncio.wait_for(asyncio.to_thread(websocket.receive_bytes), timeout=2)

        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.to_thread(websocket.receive_bytes), timeout=0.5)


@patch(
    "photobooth.services.acquisition.AcquisitionService.next_frame",
    side_effect=[DUMMY_FRAME, BackendNotRunning("simulate backend stop")],
)
@pytest.mark.parametrize("explicit", [False, True])
def test_websocket_stream(mock_gen_stream, client: TestClient, explicit):
    backend_id = appconfig.cameras.backend_video_id if explicit else None
    query = f"?backend_id={backend_id}&index_subdevice=1" if explicit else ""
    with client.websocket_connect(f"ws://test/api/aquisition/stream{query}") as websocket:
        # Receive one frame

        websocket.send_text("ready")

        frame = websocket.receive_bytes()
        assert frame.startswith(b"\xff\xd8")
        assert frame.endswith(b"\xff\xd9")
        assert len(frame) > 100

    mock_gen_stream.assert_any_call(backend_id, 1 if explicit else None, after=None)


def test_websocket_rejects_legacy_index(client: TestClient):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("ws://test/api/aquisition/stream?index_device=0"):
        pytest.fail("Legacy index was accepted")
    assert exc.value.code == 1008


def test_websocket_rejects_disabled_livestream_and_unknown_backend(client: TestClient):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("ws://test/api/aquisition/stream?backend_id=Unknown0"):
        pytest.fail("Unknown backend was accepted")
    assert exc.value.code == 1008

    appconfig.cameras.enable_livestream = False
    with pytest.raises(WebSocketDisconnect) as exc2, client.websocket_connect("ws://test/api/aquisition/stream"):
        pytest.fail("Disabled livestream was accepted")
    assert exc2.value.code == 1008


@pytest.mark.asyncio
async def test_websocket_exits_after_send_failure():
    from photobooth.routers.api.acquisition import websocket_endpoint

    ws = mock.AsyncMock()
    ws.query_params = {}
    ws.receive_text.return_value = "ready"
    ws.send_bytes.side_effect = [None, RuntimeError("broken pipe")]

    with patch("photobooth.services.acquisition.AcquisitionService.next_frame", return_value=DUMMY_FRAME):
        await websocket_endpoint(ws)

    assert ws.receive_text.await_count == 1
    ws.close.assert_awaited_once_with(code=1011, reason="send failed")


def test_stream_exception_disabled(client: TestClient):
    # disable livestream
    appconfig.cameras.enable_livestream = False

    # shall result in error 405
    response = client.get("/aquisition/stream.mjpg")
    assert response.status_code == 405
    assert "detail" in response.json()


def test_capture_multicamera(client: TestClient):
    response = client.get("/aquisition/multicam")
    assert response.status_code == 200

    files: list[str] = response.json()

    for file in files:
        with Image.open(file) as img:
            img.verify()


def test_backend_id_api_rejects_indices_and_unknown_devices(client: TestClient):
    assert client.get("/aquisition/mode/0/video").status_code == 422
    assert client.get("/aquisition/mode/Unknown0/video").status_code == 404
    assert client.get("/aquisition/stream.mjpg?index_device=0").status_code == 422
    assert client.get("/aquisition/stream.mjpg?backend_id=1").status_code == 422
    assert client.get("/aquisition/stream.mjpg?backend_id=Unknown0").status_code == 404


def test_mode_command_is_refused_while_recording(client: TestClient):
    with patch("photobooth.services.acquisition.AcquisitionService.request_mode", side_effect=CameraBusy("recording a video")):
        response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_video_id}/standby")

    assert response.status_code == 409


@patch("photobooth.services.acquisition.AcquisitionService.next_frame", side_effect=[DUMMY_FRAME, BackendNotRunning("stop")])
def test_stream_selects_backend_by_id(mock_stream, client: TestClient):
    backend_id = appconfig.cameras.backend_video_id
    response = client.get(f"/aquisition/stream.mjpg?backend_id={backend_id}&index_subdevice=1")
    assert response.status_code == 200
    mock_stream.assert_called_with(backend_id, 1, after=DUMMY_FRAME.seq)


@pytest.mark.asyncio
async def test_websocket_sends_no_outdated_frame_while_the_camera_is_silent():
    from photobooth.routers.api.acquisition import websocket_endpoint

    new_frame = Frame(b"new", seq=2, timestamp=1.0)
    ws = mock.AsyncMock()
    ws.query_params = {}
    # nothing to read while waiting for the frame: TimeoutError, once per attempt
    ws.receive_text.side_effect = ["ready", *[TimeoutError] * 6, WebSocketDisconnect()]

    with (
        patch("photobooth.services.acquisition.AcquisitionService.next_frame", side_effect=[DUMMY_FRAME, *[TimeoutError] * 6, new_frame]),
        patch("photobooth.services.acquisition.AcquisitionService.is_available", return_value=True),
    ):
        await websocket_endpoint(ws)

    assert ws.send_bytes.await_args_list == [mock.call(DUMMY_JPEG), mock.call(b"new")]
    ws.close.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("available", "frames", "delivered"),
    [
        ([True] * 6, [TimeoutError] * 6 + [DUMMY_FRAME], True),
        ([True, True, False], [TimeoutError] * 3, False),  # the camera does not come back
        ([], [RuntimeError("no such view")] * 3, False),  # waiting does not help
    ],
)
async def test_websocket_opened_while_the_camera_is_silent(available: list[bool], frames: list, delivered: bool):
    """there is no last frame to show yet, e.g. during a photo that takes long"""
    from photobooth.routers.api.acquisition import websocket_endpoint

    ws = mock.AsyncMock()
    ws.query_params = {}
    # nothing to read while waiting for the frame, afterwards the client leaves
    ws.receive_text.side_effect = [*[TimeoutError] * 6, WebSocketDisconnect()] if delivered else TimeoutError

    with (
        patch("photobooth.services.acquisition.AcquisitionService.next_frame", side_effect=frames),
        patch("photobooth.services.acquisition.AcquisitionService.is_available", side_effect=available),
    ):
        await websocket_endpoint(ws)

    if delivered:
        ws.send_bytes.assert_awaited_once_with(DUMMY_JPEG)
        ws.close.assert_not_awaited()
    else:
        ws.send_bytes.assert_not_awaited()
        ws.close.assert_awaited_once_with(code=1011, reason="camera failed")


@pytest.mark.asyncio
async def test_websocket_stops_waiting_for_a_client_that_left():
    """a camera that is fine but silent would otherwise be asked for frames forever"""
    from photobooth.routers.api.acquisition import websocket_endpoint

    ws = mock.AsyncMock()
    ws.query_params = {}
    ws.receive_text.side_effect = [TimeoutError, WebSocketDisconnect()]

    with (
        patch("photobooth.services.acquisition.AcquisitionService.next_frame", side_effect=[TimeoutError] * 6) as next_frame,
        patch("photobooth.services.acquisition.AcquisitionService.is_available", return_value=True),
        patch("photobooth.routers.api.acquisition.sse_service.dispatch_event") as dispatch_event,
    ):
        await websocket_endpoint(ws)

    assert next_frame.call_count == 2
    ws.close.assert_not_awaited()
    # the log records are sent as events as well, but no error is shown to anybody
    assert not [c for c in dispatch_event.call_args_list if isinstance(c.args[0], SseEventTranslateableFrontendNotification)]
