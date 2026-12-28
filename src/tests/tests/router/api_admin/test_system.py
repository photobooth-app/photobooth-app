import platform
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from photobooth.container import container


@pytest.fixture(params=["/admin/system/systemctl/start", "/admin/system/systemctl/restart", "/admin/system/systemctl/stop"])
def system_systemctl_endpoint(request):
    yield request.param


@pytest.fixture(params=["/admin/system/systemctl/install", "/admin/system/systemctl/uninstall"])
def system_systemctl_installuninstall_endpoint(request):
    yield request.param


def test_system_systemctl_requires_auth(client: TestClient, system_systemctl_endpoint):
    response = client.get(system_systemctl_endpoint, headers={"Authorization": ""})
    assert response.status_code == 401


def test_system_systemctl_endpoints(client_authenticated: TestClient, system_systemctl_endpoint):
    with patch.object(container.system_service, "util_systemd_control") as mock:
        response = client_authenticated.get(system_systemctl_endpoint)
        assert response.status_code == 200

        mock.assert_called()


@patch("subprocess.run")
def test_system_systemctl_installuninstall_endpoints(
    mock_run: MagicMock, client_authenticated: TestClient, system_systemctl_installuninstall_endpoint, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # never touch the service file of the user running the tests, uninstall needs one to remove
    service_file = tmp_path / "photobooth-app.service"
    if platform.system() == "Linux":
        service_file.touch()
    monkeypatch.setattr("photobooth.services.system.PHOTOBOOTH_APP_SERVICE_FILE", service_file)

    response = client_authenticated.get(system_systemctl_installuninstall_endpoint)

    if platform.system() == "Linux":
        assert response.status_code == 200
        mock_run.assert_called()
    else:
        assert response.status_code == 500


def test_system_systemctl_nonexistant_endpoint(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/system/systemctl/xxx")
    assert response.status_code == 422
