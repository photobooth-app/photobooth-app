import logging
from collections.abc import Generator
from typing import cast
from unittest.mock import patch

import pytest
from gpiozero import Device
from gpiozero.pins.mock import MockFactory, MockPin

from photobooth.appconfig import appconfig
from photobooth.container import Container, container
from photobooth.plugins.gpio_lights.config import GpioLight
from photobooth.plugins.gpio_lights.gpio_lights import GpioLights

from ..util import get_impl_func_for_plugin

logger = logging.getLogger(name=None)


def test_disabled_light_leaves_pin_unused():
    plugin = GpioLights()
    plugin._config.enabled = True
    plugin._config.gpio_lights = [
        GpioLight(enable=False, gpio_pin=5, events=["on@start"]),
        GpioLight(enable=True, gpio_pin=6, active_high=True, events=["on@start"]),
    ]

    try:
        plugin.start()
        pin_factory = Device.pin_factory
        assert isinstance(pin_factory, MockFactory)
        assert pin_factory.pin(5).function == "input"
        assert pin_factory.pin(6).function == "output"
        assert pin_factory.pin(6).state
    finally:
        plugin.stop()


# need fixture on module scope otherwise tests fail because GPIO lib gets messed up
@pytest.fixture(scope="module")
def _container() -> Generator[Container, None, None]:
    gpio_lights_plugin = cast(GpioLights, container.pluginmanager_service.get_plugin("photobooth.plugins.gpio_lights.gpio_lights"))
    gpio_lights_plugin._config.enabled = True

    container.start()
    yield container
    container.stop()


def test_hooks_integration(_container: Container):
    gpio_lights_plugin = cast(GpioLights, _container.pluginmanager_service.get_plugin("photobooth.plugins.gpio_lights.gpio_lights"))
    assert gpio_lights_plugin is not None

    mock_hookimpl = get_impl_func_for_plugin(gpio_lights_plugin, _container.pluginmanager_service.pm.hook.sm_on_enter_state)
    with patch.object(mock_hookimpl, "function") as mock_hook:
        _container.processing_service.trigger_action(appconfig.actions.image[0].id)
        _container.processing_service.wait_until_job_finished()

        mock_hook.assert_called()


def test_light_switched_during_process(_container: Container):
    gpio_lights_plugin = cast(GpioLights, _container.pluginmanager_service.get_plugin("photobooth.plugins.gpio_lights.gpio_lights"))

    assert gpio_lights_plugin._digital_output_devices[0]
    pin = cast(MockPin, gpio_lights_plugin._digital_output_devices[0].pin)
    pin.clear_states()

    _container.processing_service.trigger_action(appconfig.actions.image[0].id)
    _container.processing_service.wait_until_job_finished()

    # could use also pin.assert_states but strict is false and so it would not fail if more states are present.
    for actual, expected in zip(pin.states, [True, False, True], strict=True):
        assert actual.state == expected


def test_light_switched_during_process_turn_off_after_capture(_container: Container):
    gpio_lights_plugin = cast(GpioLights, _container.pluginmanager_service.get_plugin("photobooth.plugins.gpio_lights.gpio_lights"))
    gpio_lights_plugin._digital_output_devices[0]._events = ["on@countdown_start", "off@after_capture"]

    assert gpio_lights_plugin._digital_output_devices[0]

    pin = cast(MockPin, gpio_lights_plugin._digital_output_devices[0].pin)
    pin.clear_states()

    _container.processing_service.trigger_action(appconfig.actions.collage[0].id)
    _container.processing_service.wait_until_job_finished()

    # could use also pin.assert_states but strict is false and so it would not fail if more states are present.
    for actual, expected in zip(pin.states, [True, False, True, False, True], strict=True):
        assert actual.state == expected

    pin.clear_states()

    gpio_lights_plugin._digital_output_devices[0]._events = ["on@countdown_start", "off@after_finished"]

    _container.processing_service.trigger_action(appconfig.actions.collage[0].id)
    _container.processing_service.wait_until_job_finished()

    # could use also pin.assert_states but strict is false and so it would not fail if more states are present.
    for actual, expected in zip(pin.states, [True, False, True], strict=True):
        assert actual.state == expected
