import logging
from unittest import mock
from unittest.mock import patch

from fastapi.testclient import TestClient

from photobooth.appconfig import appconfig
from photobooth.container import container
from photobooth.services.processing import ProcessingService
from photobooth.utils.exceptions import ProcessMachineOccupiedError

logger = logging.getLogger(name=None)


def test_chose_1pic(client: TestClient):
    with patch.object(container.processing_service, "trigger_action") as mock:
        # emulate action
        response = client.get(f"/actions/{appconfig.actions.image[0].id}")
        assert response.status_code == 200

        mock.assert_called()


def test_chose_1pic_occupied(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = ProcessMachineOccupiedError("mock error")

    with patch.object(ProcessingService, "trigger_action", error_mock):
        response = client.get(f"/actions/{appconfig.actions.image[0].id}")
        assert response.status_code == 400


def test_chose_1pic_otherexception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(ProcessingService, "trigger_action", error_mock):
        response = client.get(f"/actions/{appconfig.actions.image[0].id}")
        assert response.status_code == 500


def test_chose_collage(client: TestClient):
    with patch.object(container.processing_service, "trigger_action") as mock:
        # emulate action
        response = client.get(f"/actions/{appconfig.actions.collage[0].id}")
        assert response.status_code == 200

        mock.assert_called()


def test_chose_animation(client: TestClient):
    with patch.object(container.processing_service, "trigger_action") as mock:
        # emulate action
        response = client.get(f"/actions/{appconfig.actions.animation[0].id}")
        assert response.status_code == 200

        mock.assert_called()


def test_chose_video(client: TestClient):
    with patch.object(container.processing_service, "trigger_action") as mock:
        # emulate action
        response = client.get(f"/actions/{appconfig.actions.video[0].id}")
        assert response.status_code == 200

        mock.assert_called()


def test_chose_multicamera(client: TestClient):
    with patch.object(container.processing_service, "trigger_action") as mock:
        # emulate action
        response = client.get(f"/actions/{appconfig.actions.multicamera[0].id}")
        assert response.status_code == 200

        mock.assert_called()


def test_invalid_action_ids(client: TestClient):
    assert client.get("/actions/0").status_code == 422
    assert client.get("/actions/image/0").status_code == 404
    assert client.get("/actions/Unknown1").status_code == 404
    assert client.get(f"/actions/{appconfig.share.actions[0].id}").status_code == 404
