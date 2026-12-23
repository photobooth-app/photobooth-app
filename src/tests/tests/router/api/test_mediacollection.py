from unittest import mock
from unittest.mock import patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from photobooth.container import container
from photobooth.database.schemas import MediaitemPublic
from photobooth.services.collection import MediacollectionService


def test_get_items(client: TestClient):
    response = client.get("/mediacollection/")

    assert response.status_code == 200
    MediaitemPublic.model_validate(response.json()[0])


def test_get_items_exception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(MediacollectionService, "list_items", error_mock):
        response = client.get("/mediacollection/")
        assert response.status_code == 500
        assert "detail" in response.json()


def test_get_item(client: TestClient):
    mediaitem = container.mediacollection_service.get_item_latest()
    response = client.get(f"/mediacollection/{mediaitem.id}")

    assert response.status_code == 200
    assert MediaitemPublic.model_validate(response.json()) == MediaitemPublic.model_validate(mediaitem)


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_unknown_item_not_found(client: TestClient, method: str):
    response = client.request(method, f"/mediacollection/{uuid4()}")

    assert response.status_code == 404


def test_get_item_exception(client: TestClient):
    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception()

    with patch.object(MediacollectionService, "get_item", error_mock):
        mediaitem = container.mediacollection_service.get_item_latest()
        response = client.get(f"/mediacollection/{mediaitem.id}")
        assert response.status_code == 500
        assert "detail" in response.json()


@patch("pathlib.Path.unlink")
def test_delete_item(mock_remove, client: TestClient):
    mediaitem = container.mediacollection_service.get_item_latest()

    response = client.delete(f"/mediacollection/{mediaitem.id}")

    assert response.is_success

    # check os.remove was invoked
    mock_remove.assert_called()
