import logging
from unittest import mock
from unittest.mock import patch

from fastapi.testclient import TestClient

from photobooth.container import container
from photobooth.services.share import ShareService

logger = logging.getLogger(name=None)


def test_get_stats_reset_all(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/share/cntr/reset/")
    assert response.status_code == 204


def test_get_stats_reset_all_error(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(ShareService, "limit_counter_reset_all", error_mock):
        response = client_authenticated.get("/admin/share/cntr/reset/")
        assert response.status_code == 500


def test_get_limits_reset(client_authenticated: TestClient):
    container.share_service.record_successful_share("Test0001")
    response = client_authenticated.get("/admin/share/cntr/reset/Test0001")
    assert response.status_code == 204


def test_get_limits_reset_nonexistant_failsilent(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/share/cntr/reset/Absent01")
    assert response.status_code == 204


def test_get_limits_reset_error(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(ShareService, "limit_counter_reset", error_mock):
        response = client_authenticated.get("/admin/share/cntr/reset/Mock0001")
        assert response.status_code == 500
