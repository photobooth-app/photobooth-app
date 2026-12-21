"""
submit events on gpio pin interrups

Pin Numbering: https://gpiozero.readthedocs.io/en/stable/recipes.html#pin-numbering

"""

import logging
import shlex
import subprocess
from collections.abc import Callable
from typing import Any

from gpiozero import Button as ZeroButton
from gpiozero.exc import BadPinFactory

from ..appconfig import appconfig
from .base import BaseService
from .collection import MediacollectionService
from .config.action_ids import JOB, SYSTEM
from .config.models.trigger import TriggerType
from .processing import ProcessingService
from .share import ShareService

logger = logging.getLogger(__name__)
HOLD_TIME_SHUTDOWN = 2
HOLD_TIME_REBOOT = 2
DEBOUNCE_TIME = 0.04


class Button(ZeroButton):
    def _fire_held(self):
        assert self.pin_factory
        # workaround for bug in gpiozero https://github.com/gpiozero/gpiozero/issues/697
        # https://github.com/gpiozero/gpiozero/issues/697#issuecomment-1480117579
        # Sometimes the kernel omits edges, so if the last
        # deactivating edge is omitted held keeps firing. So
        # check the current value and send a fake edge to
        # EventsMixin to stop the held events.
        if self.value:
            super()._fire_held()
        else:
            self._fire_events(self.pin_factory.ticks(), False)


class PinHandler:
    _instances: dict[str, "PinHandler"] = {}  # Class-level cache for pin instances

    def __new__(cls, pin_number: str | int, hold_time=1.0):
        if pin_number in ("", None):  # "0" or 0 are valid pin_number
            logger.info("Ignored setup gpio-pinhandler because the pin_number given is empty.")
            return None
        # ensure it's str always
        pin_number = str(pin_number)  # doesn't harm underlying gpiozero lib but instances[] lookup works

        try:
            return cls._instances[pin_number]
        except KeyError:
            _new_instance = super().__new__(cls)
            _new_instance.__init_new__(pin_number, hold_time)
            cls._instances[pin_number] = _new_instance
            return _new_instance

    def __init_new__(self, pin_number, hold_time):
        self.button = Button(pin_number, hold_time=hold_time, bounce_time=DEBOUNCE_TIME)

        self.callbacks: dict[TriggerType, list[tuple[Callable[..., None], tuple, dict[str, Any]]]] = {
            "pressed": [],
            "released": [],
            "longpress": [],
        }

        self._pressed = False
        self.button.when_activated = self._handle_pressed
        self.button.when_deactivated = self._handle_released
        self.button.when_held = self._handle_longpress

    @classmethod
    def _teardown(cls):
        if not cls._instances:
            return  # nothing to tear down

        logger.info("closing all gpio pin handler instances")

        # button.close() joins gpiozero's hold thread, which polls for the stop signal every 0.1s only.
        # signal all threads first so they end simultaneously instead of adding up the delay for every pin.
        for instance in cls._instances.values():
            if instance.button._hold_thread:
                instance.button._hold_thread.stopping.set()

        closed_pins = []
        while cls._instances:
            pin, instance = cls._instances.popitem()
            try:
                instance.button.close()
                del instance
                closed_pins.append(pin)
            except Exception as exc:
                logger.error(f"error closing pin {pin} properly: {exc}")

        cls._instances.clear()

        logger.debug(f"closed gpio pin instances {closed_pins}")

    def _handle_event(self, event_type: TriggerType):
        for cb, args, kwargs in self.callbacks[event_type]:
            try:
                cb(*args, **kwargs)
            except Exception as exc:
                logger.error(f"error during gpio callback execution: {exc}")
                # no reraise!

    def _handle_pressed(self):
        self._pressed = True
        if not self.callbacks["longpress"]:
            self._handle_event("pressed")

    def _handle_released(self):
        short_press = self._pressed
        self._pressed = False
        if self.callbacks["longpress"]:
            if not short_press:
                return
            self._handle_event("pressed")
        self._handle_event("released")

    def _handle_longpress(self):
        if self._pressed and self.callbacks["longpress"]:
            self._pressed = False
            self._handle_event("longpress")

    def register_callback(self, event_type: TriggerType, callback: Callable[..., None], *args, **kwargs):
        entry = (callback, args, kwargs)
        if entry not in self.callbacks[event_type]:
            # getattr __name__ and fallback if not avail because magic mocks for testing do not have __name__
            logger.info(f"for {self.button.pin} register callback {str(getattr(callback, '__name__', callback))}({args},{kwargs}) ")
            self.callbacks[event_type].append(entry)

    @classmethod
    def pins_assigned(cls):
        return [gpio for gpio in sorted(cls._instances.keys())]


class GpioService(BaseService):
    def __init__(
        self,
        processing_service: ProcessingService,
        share_service: ShareService,
        mediacollection_service: MediacollectionService,
    ):
        super().__init__()

        self._processing_service = processing_service
        self._share_service = share_service
        self._mediacollection_service = mediacollection_service

    def _handle_shutdown(self):
        logger.info("Shutting down host")
        args = shlex.split(appconfig.misc.cmd_shutdown)
        if not args:
            raise ValueError("Shutdown command is empty")
        subprocess.check_call(args)

    def _handle_reboot(self):
        logger.info("Rebooting host")
        args = shlex.split(appconfig.misc.cmd_reboot)
        if not args:
            raise ValueError("Reboot command is empty")
        subprocess.check_call(args)

    def _dispatch(self, actions: dict[str, str]):
        # Snapshot the state once, even if a callback immediately starts or ends a job.
        if "job" in actions and self._processing_service.is_user_input_requested():
            controls = {
                "job.next": self._processing_service.continue_process,
                "job.reject": self._processing_service.reject_capture,
                "job.abort": self._processing_service.abort_process,
            }
            controls[actions["job"]]()
        elif "capture" in actions and not self._processing_service.is_occupied():
            self._processing_service.trigger_action(actions["capture"])
        elif "share" in actions:
            self._share_service.share(self._mediacollection_service.get_item_latest(), actions["share"])

    @staticmethod
    def _open_pin(pin: str, hold_time: float):
        try:
            return PinHandler(pin, hold_time=hold_time)
        except BadPinFactory:
            raise
        except Exception:
            logger.exception("Skipping unavailable GPIO pin %s", pin)
            return None

    def init_io(self):
        registry = appconfig.action_registry()
        share_ids = {key for key, entry in registry.items() if entry and entry[0] == "share"}
        controls = {"system.shutdown": self._handle_shutdown, "system.reboot": self._handle_reboot}
        events: dict[tuple[str, TriggerType], dict[str, str]] = {}
        bindings = list(appconfig.triggers.active_gpio(share_ids))
        holds = {b.pin.strip() for b in bindings if b.trigger_on == "longpress"}
        for binding in bindings:
            target = binding.action_id
            pin = binding.pin.strip()
            if target in SYSTEM:
                button = self._open_pin(pin, hold_time=HOLD_TIME_SHUTDOWN)
                if button:
                    button.register_callback("longpress", controls[target])
                continue
            if target in JOB:
                kind = "job"
            elif registry.get(target):
                kind = "share" if target in share_ids else "capture"
            else:
                logger.warning("Skipping GPIO binding with invalid action %s", target)
                continue
            # A short press is dispatched once on release when a hold is configured.
            event = "pressed" if pin in holds and binding.trigger_on == "released" else binding.trigger_on
            events.setdefault((pin, event), {})[kind] = target

        for (pin, event), actions in events.items():
            button = self._open_pin(pin, hold_time=0.6)
            if button:
                button.register_callback(event, self._dispatch, actions)

        logger.info(f"Pins assigned to GPIO {PinHandler.pins_assigned()}")

    def start(self):
        super().start()

        if not appconfig.triggers.gpio_enabled:
            super().disabled()
            return

        try:
            self.init_io()
            if not PinHandler.pins_assigned():
                super().disabled()
                return
        except BadPinFactory:
            # use separate exception without log actual exception because it looks like everything is breaking apart but only gpio is not supported.
            logger.warning("GPIOzero is enabled but could not find a supported pin factory. Hardware is not supported.")
            super().disabled()
            return
        except Exception:
            logger.exception("GPIO initialization failed")
            PinHandler._teardown()
            super().disabled()
            return

        logger.info("gpio enabled - listeners installed")

        super().started()

    def stop(self):
        super().stop()

        PinHandler._teardown()

        super().stopped()
