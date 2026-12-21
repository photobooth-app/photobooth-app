import logging
import subprocess
import sys
from unittest.mock import patch

import pytest

from photobooth.services.system import SERVICE_NAME, SystemService

logger = logging.getLogger(name=None)


@pytest.mark.skipif(not sys.platform == "linux", reason="requires linux platform")
def test_systemd_control_start_does_not_require_active():
    systemservice: SystemService = SystemService()

    with patch.object(subprocess, "run") as mock:
        systemservice.util_systemd_control("start")
        mock.assert_called_once_with(["systemctl", "--user", "start", SERVICE_NAME], timeout=10, check=True)


@pytest.mark.skipif(not sys.platform == "linux", reason="requires linux platform")
def test_systemd_control_restart_checks_active_first():
    systemservice: SystemService = SystemService()

    with patch.object(subprocess, "run") as mock:
        systemservice.util_systemd_control("restart")
        assert mock.call_count == 2
        mock.assert_any_call(args=["systemctl", "--user", "is-active", "--quiet", SERVICE_NAME], timeout=10, check=True)
        mock.assert_any_call(["systemctl", "--user", "restart", SERVICE_NAME], timeout=10, check=True)

    with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(3, ["systemctl"])) as mock:
        systemservice.util_systemd_control("restart")
        mock.assert_called_once()


@pytest.mark.skipif(not sys.platform == "linux", reason="requires linux platform")
def test_systemd_install_and_uninstall_propagate_systemctl_failure(tmp_path, monkeypatch):
    systemservice: SystemService = SystemService()
    monkeypatch.setattr("photobooth.services.system.PHOTOBOOTH_APP_SERVICE_FILE", tmp_path / "photobooth-app.service")

    with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["systemctl"])) as mock:
        with pytest.raises(RuntimeError, match="error enable the service"):
            systemservice.install_service()
        mock.assert_called_once_with(["systemctl", "--user", "enable", f"{SERVICE_NAME}.service"], timeout=10, check=True)

    with patch.object(subprocess, "run", side_effect=subprocess.CalledProcessError(1, ["systemctl"])) as mock:
        with pytest.raises(RuntimeError, match="error disable the service"):
            systemservice.uninstall_service()
        mock.assert_called_once_with(["systemctl", "--user", "disable", f"{SERVICE_NAME}.service"], timeout=10, check=True)
