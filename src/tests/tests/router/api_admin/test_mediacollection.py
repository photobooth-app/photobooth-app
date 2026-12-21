from unittest import mock
from unittest.mock import patch

from fastapi.testclient import TestClient

from photobooth.services.collection import MediacollectionService


def test_delete_items_requires_auth(client: TestClient):
    response = client.delete("/admin/mediacollection/", headers={"Authorization": ""})
    assert response.status_code == 401


@patch("pathlib.Path.unlink")
def test_delete_items(mock_remove, client_authenticated: TestClient):
    response = client_authenticated.delete("/admin/mediacollection/")

    assert response.is_success

    # check os.remove was invoked
    mock_remove.assert_called()


def test_delete_items_exception(client_authenticated: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(MediacollectionService, "clear_all", error_mock):
        response = client_authenticated.delete("/admin/mediacollection/")
        assert response.status_code == 500
        assert "detail" in response.json()
