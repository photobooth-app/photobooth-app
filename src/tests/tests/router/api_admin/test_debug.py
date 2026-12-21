from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient


def test_read_log_requires_auth(client: TestClient):
    response = client.get("/admin/debug/log/latest", headers={"Authorization": ""})
    assert response.status_code == 401


def test_read_log(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/debug/log/latest")
    assert response.status_code == 200


def test_read_log_empty(client_authenticated: TestClient):
    with patch.object(Path, "glob", return_value=[]):
        response = client_authenticated.get("/admin/debug/log/latest")

        assert response.status_code == 404
        assert "detail" in response.json()


def test_read_log_err(client_authenticated: TestClient):
    with patch.object(Path, "read_text", side_effect=RuntimeError()):
        response = client_authenticated.get("/admin/debug/log/latest")

        assert response.status_code == 500
        assert "detail" in response.json()
