import logging
import time
from queue import Queue
from unittest.mock import MagicMock

import pytest

from photobooth.plugins.wled import wled as wled_module
from photobooth.plugins.wled.wled import Wled, WledConfig, WledPreset

logger = logging.getLogger(name=None)


def _require_wled_hardware():
    if not WledConfig().common.serial_port:
        pytest.skip("no serial port defined, skipping test")


@pytest.fixture()
def wled_plugin():
    # setup
    ws = Wled()

    yield ws


def test_disabled(wled_plugin: Wled):
    """should just fail in silence if disabled but app triggers some presets"""
    wled_plugin._config.common.enabled = False
    wled_plugin._config.common.serial_port = ""

    wled_plugin.start()

    # test this, because should be ignored, no error
    wled_plugin.send_preset(WledPreset.STANDBY)


def test_enabled_nonexistentserialport(wled_plugin: Wled):
    """should just fail in silence if disabled but app triggers some presets"""

    wled_plugin._config.common.enabled = True
    wled_plugin._config.common.serial_port = "nonexistentserialport"

    # start service on nonexistant port shall not fail - it tries to reconnect and never shall fail
    wled_plugin.start()
    wled_plugin.stop()


def test_enabled_emptyport(wled_plugin: Wled):
    """should just fail in silence if disabled but app triggers some presets"""

    wled_plugin._config.common.enabled = True
    wled_plugin._config.common.serial_port = ""

    # start service on nonexistant port shall not fail - it tries to reconnect and never shall fail
    wled_plugin.start()
    wled_plugin.wait_until_ready(timeout=0.05)


def test_device_init_closes_serial_on_timeout_and_non_wled(monkeypatch: pytest.MonkeyPatch):
    fake_serial = MagicMock()
    fake_serial.readline.return_value = b""
    monkeypatch.setattr(wled_module.serial, "Serial", MagicMock(return_value=fake_serial))

    ws = Wled()
    ws._config.common.serial_port = "/dev/fake"
    with pytest.raises(TimeoutError):
        ws.device_init()

    fake_serial.close.assert_called_once()
    assert ws._serial is None

    fake_serial2 = MagicMock()
    fake_serial2.readline.return_value = b"OTHER_SERIAL_DEVICE\n"
    monkeypatch.setattr(wled_module.serial, "Serial", MagicMock(return_value=fake_serial2))
    assert ws.device_init() is False
    fake_serial2.close.assert_called_once()
    assert ws._serial is None


def test_teardown_clears_queue_and_serial():
    ws = Wled()
    fake_serial = MagicMock()
    ws._serial = fake_serial
    ws._queue = Queue(maxsize=3)

    ws.teardown_resource()

    assert ws._queue is None
    assert ws._serial is None
    fake_serial.cancel_read.assert_called_once()
    fake_serial.close.assert_called_once()
    # subsequent presets after teardown should be ignored silently
    ws.send_preset(WledPreset.STANDBY)


def test_stop_does_not_wait_long_for_next_preset(monkeypatch: pytest.MonkeyPatch):
    fake_serial = MagicMock()
    fake_serial.readline.return_value = b"WLED 20250101\n"
    monkeypatch.setattr(wled_module.serial, "Serial", MagicMock(return_value=fake_serial))

    ws = Wled()
    ws._config.common.enabled = True
    ws._config.common.serial_port = "/dev/fake"
    ws.start()
    assert ws.wait_until_ready()
    time.sleep(0.35)  # initial preset is sent, service waits for the next one now

    started = time.monotonic()
    ws.stop()

    assert time.monotonic() - started < 0.3
    fake_serial.close.assert_called_once()


def test_restart_class(wled_plugin: Wled):
    _require_wled_hardware()
    wled_plugin.start()
    # no waiting, the service thread is probably still starting up but we ASK to stop it right away...
    wled_plugin.stop()
    wled_plugin.start()
    wled_plugin.wait_until_ready()
    wled_plugin.stop()


def test_change_presets(wled_plugin: Wled):
    _require_wled_hardware()
    wled_plugin.start()
    logger.debug("getting service, starting resource")

    if not wled_plugin.wait_until_ready():
        raise AssertionError("service did not get up")

    wled_plugin.send_preset(WledPreset.THRILL)
    time.sleep(0.5)
    wled_plugin.send_preset(WledPreset.SHOOT)
    time.sleep(0.5)
    wled_plugin.send_preset(WledPreset.RECORD)
    time.sleep(0.5)
    wled_plugin.send_preset(WledPreset.STANDBY)
    time.sleep(0.1)
