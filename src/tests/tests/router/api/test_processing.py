import io
import logging
from pathlib import Path
from unittest import mock
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi import BackgroundTasks
from fastapi.testclient import TestClient
from PIL import Image, ImageOps

from photobooth.appconfig import appconfig
from photobooth.container import container
from photobooth.routers.api.processing import api_get_approval_image
from photobooth.services.processing import ProcessingService
from photobooth.services.processor.models import Capture

from ...util import get_jpeg

logger = logging.getLogger(name=None)


def test_chose_video_stoprecording(client: TestClient):
    with patch.object(container.processing_service, "queue_external_event") as mock:
        # emulate action
        response = client.get("/processing/next")
        assert response.status_code == 200

        mock.assert_called_with("next")


def test_confirm_reject_abort(client: TestClient):
    with patch.object(container.processing_service, "continue_process") as mock:
        # emulate action
        response = client.get("/processing/confirm")
        assert response.status_code == 200

        mock.assert_called()

    with patch.object(container.processing_service, "reject_capture") as mock:
        # emulate action
        response = client.get("/processing/reject")
        assert response.status_code == 200

        mock.assert_called()

    with patch.object(container.processing_service, "abort_process") as mock:
        # emulate action
        response = client.get("/processing/abort")
        assert response.status_code == 200

        mock.assert_called()


@pytest.mark.parametrize("command", ["next", "confirm", "reject", "abort"])
def test_command_without_waiting_job_is_a_conflict(client: TestClient, command: str):
    response = client.get(f"/processing/{command}")

    assert response.status_code == 409
    assert "detail" in response.json()


def test_confirm_exception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(ProcessingService, "continue_process", error_mock):
        response = client.get("/processing/confirm")
        assert response.status_code == 500
        assert "detail" in response.json()


def test_reject_exception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(ProcessingService, "reject_capture", error_mock):
        response = client.get("/processing/reject")
        assert response.status_code == 500
        assert "detail" in response.json()


def test_abort_exception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(ProcessingService, "abort_process", error_mock):
        response = client.get("/processing/abort")
        assert response.status_code == 500
        assert "detail" in response.json()


def test_api_get_approval_image_success(client: TestClient, tmp_path: Path):
    capture_id = uuid4()
    file_in = Path(tmp_path, "file_in.jpg")
    file_in.write_bytes(get_jpeg((800, 500)).getbuffer())

    fake_capture = Capture(filepath=file_in, uuid=capture_id)

    with patch("photobooth.services.processing.ProcessingService.get_capture", return_value=fake_capture):
        response = client.get(f"/processing/approval/{capture_id}")
        assert response.status_code == 200

        # Response should be a valid image
        img = Image.open(io.BytesIO(response.content))
        img.verify()


def test_api_get_approval_image_not_found(client: TestClient):
    capture_id = uuid4()

    with patch("photobooth.services.processing.ProcessingService.get_capture", side_effect=FileNotFoundError("not found")):
        response = client.get(f"/processing/approval/{capture_id}")
        assert response.status_code == 404
        assert "cannot be found" in response.json()["detail"]


@pytest.mark.parametrize("method, expected", [("bicubic", Image.Resampling.BICUBIC), ("lanczos", Image.Resampling.LANCZOS)])
def test_approval_resampling(tmp_path, method, expected):
    appconfig.mediaprocessing.display_resampling_method = method
    capture = Capture(tmp_path / "capture.jpg", target_width=100, target_height=100)
    capture.filepath.write_bytes(get_jpeg((400, 300)).getvalue())
    with patch.object(container.processing_service, "get_capture", return_value=capture), patch.object(ImageOps, "fit", wraps=ImageOps.fit) as fit:
        response = api_get_approval_image(capture.uuid, BackgroundTasks())
        Path(response.path).unlink()
        assert fit.call_args.kwargs["method"] == expected
        assert fit.call_args.args[0].size == (200, 150)  # decoded at half size, which covers the 100x100 asked for


def test_api_get_approval_image_cleans_temp_file_on_error(client: TestClient, tmp_path: Path):
    from photobooth import TMP_PATH

    capture_id = uuid4()
    file_in = Path(tmp_path, "file_in.jpg")
    file_in.write_bytes(get_jpeg((200, 150)).getbuffer())
    fake_capture = Capture(filepath=file_in, uuid=capture_id)

    before = set(Path(TMP_PATH).glob("approval_img_*"))
    with (
        patch("photobooth.services.processing.ProcessingService.get_capture", return_value=fake_capture),
        patch("photobooth.routers.api.processing.resize", side_effect=RuntimeError("resize boom")),
    ):
        response = client.get(f"/processing/approval/{capture_id}")
        assert response.status_code == 500

    after = set(Path(TMP_PATH).glob("approval_img_*"))
    assert after == before
