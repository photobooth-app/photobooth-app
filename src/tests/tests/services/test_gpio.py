import logging
import threading
import time
from collections.abc import Generator
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from gpiozero.pins.mock import MockPin

from photobooth.appconfig import appconfig
from photobooth.services import gpio as gpio_module
from photobooth.services.gpio import DEBOUNCE_TIME, GpioService, PinHandler

logger = logging.getLogger(name=None)


@pytest.fixture
def gpio_service(monkeypatch):
    # ensure GPIO is enabled
    monkeypatch.setattr(appconfig.triggers, "gpio_enabled", True)
    # shorten the hold time, so tests do not need to hold the button for seconds
    monkeypatch.setattr(gpio_module, "HOLD_TIME_SHUTDOWN", 0.1)

    # mock dependencies
    processing = MagicMock()
    processing.is_occupied.return_value = False
    processing.is_user_input_requested.return_value = False
    share = MagicMock()
    mediacollection = MagicMock()

    service = GpioService(processing, share, mediacollection)

    # reset PinHandler global state
    PinHandler._teardown()

    service.start()

    yield service, processing, share, mediacollection

    service.stop()


@pytest.fixture(scope="function")
def pinhandler1() -> Generator[PinHandler, None, None]:
    PinHandler._teardown()

    pinhandler1_1 = PinHandler(1, 0.3)
    assert pinhandler1_1
    yield pinhandler1_1

    PinHandler._teardown()


def test_pinhandler_singleton(pinhandler1: PinHandler):
    pinhandler1_1 = pinhandler1
    pinhandler1_2 = PinHandler(1, 1)
    pinhandler2_1 = PinHandler(3, 1)

    assert pinhandler1_1 is pinhandler1_2
    assert pinhandler1_1 is not pinhandler2_1


def test_pinhandler_register_two_callbacks(pinhandler1: PinHandler):
    with patch.object(PinHandler, "_handle_pressed") as mock:
        pinhandler1.register_callback("pressed", mock, 1, 1)
        pinhandler1.register_callback("pressed", mock, 1, 2)

        # drive + wait hold time
        cast(MockPin, pinhandler1.button.pin).drive_low()
        time.sleep(DEBOUNCE_TIME + 0.1)

        calllist = mock.call_args_list
        assert calllist[0].args == (1, 1)
        assert calllist[1].args == (1, 2)


def test_pinhandler_register_pressed(pinhandler1: PinHandler):
    with patch.object(PinHandler, "_handle_pressed") as mock:
        pinhandler1.register_callback("pressed", mock, 1, 1)

        # drive + wait hold time
        cast(MockPin, pinhandler1.button.pin).drive_low()
        time.sleep(DEBOUNCE_TIME + 0.1)

        assert mock.call_args.args == (1, 1)


def test_pinhandler_register_released(pinhandler1: PinHandler):
    with patch.object(PinHandler, "_handle_released") as mock:
        pinhandler1.register_callback("released", mock, 1, 1)

        # drive + wait hold time
        cast(MockPin, pinhandler1.button.pin).drive_low()
        time.sleep(DEBOUNCE_TIME + 0.1)
        cast(MockPin, pinhandler1.button.pin).drive_high()
        time.sleep(DEBOUNCE_TIME + 0.1)

        assert mock.call_args.args == (1, 1)


def test_pinhandler_register_longpress(pinhandler1: PinHandler):
    with patch.object(PinHandler, "_handle_longpress") as mock:
        pinhandler1.register_callback("longpress", mock, 1, 1)

        # drive + wait hold time
        cast(MockPin, pinhandler1.button.pin).drive_low()
        time.sleep(DEBOUNCE_TIME + 0.3 + 0.1)

        assert mock.call_args.args == (1, 1)


@patch("subprocess.check_call")
def test_button_shutdown(mock_check_call, gpio_service, monkeypatch):
    monkeypatch.setattr(appconfig.misc, "cmd_shutdown", "custom-shutdown --halt now")
    service, processing, share, mediacollection = gpio_service
    ph = PinHandler(17)
    assert ph  # only assert because we assume always to have this configured and tested

    called = threading.Event()
    mock_check_call.side_effect = lambda *_: called.set()

    cast(MockPin, ph.button.pin).drive_low()

    assert called.wait(timeout=2)

    # check subprocess.check_call was invoked with configured command
    mock_check_call.assert_called_once_with(["custom-shutdown", "--halt", "now"])


@patch("subprocess.check_call")
def test_button_reboot(mock_check_call, gpio_service, monkeypatch):
    monkeypatch.setattr(appconfig.misc, "cmd_reboot", "custom-reboot --force")
    service, processing, share, mediacollection = gpio_service
    # assert _container.gpio_service.reboot_btn
    # emulate gpio active low driven (simulates button press)
    ph = PinHandler(18)
    assert ph  # only assert because we assume always to have this configured and tested

    called = threading.Event()
    mock_check_call.side_effect = lambda *_: called.set()

    cast(MockPin, ph.button.pin).drive_low()

    assert called.wait(timeout=2)

    # check subprocess.check_call was invoked with configured command
    mock_check_call.assert_called_once_with(["custom-reboot", "--force"])


def test_action_buttons(gpio_service):
    service, processing, share, mediacollection = gpio_service

    for binding in appconfig.triggers.gpio:
        if "." in binding.action_id:
            continue
        kind, _ = appconfig.resolve_action(binding.action_id)
        ph = PinHandler(binding.pin)
        assert ph
        cast(MockPin, ph.button.pin).drive_low()
        time.sleep(DEBOUNCE_TIME + 0.1)
        if kind == "share":
            share.share.assert_any_call(mediacollection.get_item_latest(), binding.action_id)
        else:
            processing.trigger_action.assert_any_call(binding.action_id)
    assert share.share.called and processing.trigger_action.called


def test_paired_press_and_hold_are_exclusive(pinhandler1: PinHandler):
    callback = MagicMock()
    pinhandler1.register_callback("pressed", callback, "short")
    pinhandler1.register_callback("longpress", callback, "long")
    pinhandler1._handle_pressed()
    callback.assert_not_called()
    pinhandler1._handle_released()
    callback.assert_called_once_with("short")
    callback.reset_mock()
    pinhandler1._handle_pressed()
    pinhandler1._handle_longpress()
    pinhandler1._handle_released()
    callback.assert_called_once_with("long")


@pytest.mark.parametrize(("pin", "method"), [("27", "continue_process"), ("22", "reject_capture"), ("20", "abort_process")])
def test_gpio_job_inputs_do_not_start_capture(gpio_service, pin, method):
    _, processing, _, _ = gpio_service
    processing.is_user_input_requested.return_value = True
    handler = PinHandler(pin)
    assert handler
    handler._handle_pressed()
    handler._handle_released()
    getattr(processing, method).assert_called_once_with()
    processing.trigger_action.assert_not_called()


def test_unavailable_pin_does_not_block_other_inputs(monkeypatch):
    monkeypatch.setattr(appconfig.triggers, "gpio_enabled", True)
    service = GpioService(MagicMock(), MagicMock(), MagicMock())
    original = PinHandler.__init_new__

    def fail_one(self, pin, hold_time):
        if pin == "17":
            raise ValueError("unavailable")
        original(self, pin, hold_time)

    monkeypatch.setattr(PinHandler, "__init_new__", fail_one)
    try:
        service.start()
        assert "17" not in PinHandler.pins_assigned()
        assert "18" in PinHandler.pins_assigned()
        assert "27" in PinHandler.pins_assigned()
    finally:
        service.stop()
