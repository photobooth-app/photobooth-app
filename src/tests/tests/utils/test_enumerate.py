import logging
from unittest.mock import MagicMock

import pytest

from photobooth.utils import enumerate as enumerate_module
from photobooth.utils.enumerate import dslr_gphoto2, rclone_remotes, serial_ports, webcameras

logger = logging.getLogger(name=None)


def test_enum_dslr_gphoto2():

    try:
        dslr_gphoto2()
    except ImportError:
        pytest.skip(reason="gphoto2 not available")


def test_enum_webcameras():
    webcameras()


def test_enum_serial():
    serial_ports()


def test_rclone_remotes_stops_daemon_on_error(monkeypatch: pytest.MonkeyPatch):
    fake_api = MagicMock()
    fake_api.config_listremotes.side_effect = RuntimeError("rclone boom")
    monkeypatch.setattr(enumerate_module, "RcloneApi", MagicMock(return_value=fake_api))

    with pytest.raises(RuntimeError, match="rclone boom"):
        rclone_remotes()

    fake_api.start.assert_called_once()
    fake_api.stop.assert_called_once()
