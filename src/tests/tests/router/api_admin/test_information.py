import logging
from unittest import mock
from unittest.mock import patch

from fastapi.testclient import TestClient

from photobooth.services.information import InformationService

logger = logging.getLogger(name=None)


def test_get_stats_reset(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/information/cntr/reset/")
    assert response.status_code == 204


def test_get_stats_reset_action(client_authenticated: TestClient):
    assert client_authenticated.get("/admin/information/cntr/reset/image").status_code == 422
    response = client_authenticated.get("/admin/information/cntr/reset/Image001")
    assert response.status_code == 204


def test_get_stats_reset_action_error(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(InformationService, "stats_counter_reset", error_mock):
        response = client_authenticated.get("/admin/information/cntr/reset/Mock0001")
        assert response.status_code == 500


def test_get_stats_reset_all_error(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(InformationService, "stats_counter_reset_all", error_mock):
        response = client_authenticated.get("/admin/information/cntr/reset/")
        assert response.status_code == 500
