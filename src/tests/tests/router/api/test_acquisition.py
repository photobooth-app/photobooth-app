import asyncio
import io
import logging
import time
from unittest import mock
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from starlette.websockets import WebSocketDisconnect

from photobooth.appconfig import appconfig
from photobooth.services.acquisition import AcquisitionService
from photobooth.utils.exceptions import BackendNotRunning

logger = logging.getLogger(name=None)
DUMMY_JPEG = b"\xff\xd8" + b"\x00" * 200 + b"\xff\xd9"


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


def test_aquire_still_exception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(AcquisitionService, "wait_for_still_file", error_mock):
        response = client.get("/aquisition/still")
        assert response.status_code == 500
        assert "detail" in response.json()


def test_aquire_multiple_withmodechange(client: TestClient):
    for _i in range(4):
        response = client.get(f"/aquisition/mode/{appconfig.cameras.backend_stills_id}/capture")
        assert response.status_code == 202

        # virtual countdown
        time.sleep(0.2)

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
    "photobooth.services.acquisition.AcquisitionService.wait_for_lores_image",
    side_effect=[DUMMY_JPEG, BackendNotRunning("simulate backend stop")],
)
def test_mjpeg_stream_uses_configured_video_backend(mock_gen_stream, client: TestClient):
    """Without backend_id the stream must use the configured video backend."""
    response = client.get("/aquisition/stream.mjpg")
    assert response.status_code == 200
    # consume the generator so the mocked call actually happens
    _ = response.content

    mock_gen_stream.assert_called_with(None, 0)


@patch(
    "photobooth.services.acquisition.AcquisitionService.wait_for_lores_image",
    side_effect=[DUMMY_JPEG, BackendNotRunning("simulate backend stop")],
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
    "photobooth.services.acquisition.AcquisitionService.wait_for_lores_image",
    side_effect=[DUMMY_JPEG],
)
async def test_websocket_stream_stall_if_no_ready_from_client(mock_gen_stream, client: TestClient):

    with client.websocket_connect("ws://test/api/aquisition/stream") as websocket:
        # if there is no "ready" sent from client, it will not deliver a frame and receivebytes should timeout

        # first is sent, second will timeout because we did not send the ready signal.
        await asyncio.wait_for(asyncio.to_thread(websocket.receive_bytes), timeout=2)

        with pytest.raises(TimeoutError):
            await asyncio.wait_for(asyncio.to_thread(websocket.receive_bytes), timeout=2)


@patch(
    "photobooth.services.acquisition.AcquisitionService.wait_for_lores_image",
    side_effect=[DUMMY_JPEG, BackendNotRunning("simulate backend stop")],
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

    mock_gen_stream.assert_called_with(backend_id, 1 if explicit else 0)


def test_websocket_rejects_legacy_index(client: TestClient):
    with pytest.raises(WebSocketDisconnect) as exc, client.websocket_connect("ws://test/api/aquisition/stream?index_device=0"):
        pytest.fail("Legacy index was accepted")
    assert exc.value.code == 1008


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

        response_download = client.get(f"/aquisition/multicam/{file}")
        assert response_download.status_code == 200
        with Image.open(io.BytesIO(response_download.content)) as img:
            img.verify()


def test_backend_id_api_rejects_indices_and_unknown_devices(client: TestClient):
    assert client.get("/aquisition/mode/0/video").status_code == 422
    assert client.get("/aquisition/mode/Unknown0/video").status_code == 404
    assert client.get("/aquisition/stream.mjpg?index_device=0").status_code == 422
    assert client.get("/aquisition/stream.mjpg?backend_id=1").status_code == 422
    assert client.get("/aquisition/stream.mjpg?backend_id=Unknown0").status_code == 404


@patch("photobooth.services.acquisition.AcquisitionService.wait_for_lores_image", side_effect=[DUMMY_JPEG, BackendNotRunning("stop")])
def test_stream_selects_backend_by_id(mock_stream, client: TestClient):
    backend_id = appconfig.cameras.backend_video_id
    response = client.get(f"/aquisition/stream.mjpg?backend_id={backend_id}&index_subdevice=1")
    assert response.status_code == 200
    mock_stream.assert_called_with(backend_id, 1)
