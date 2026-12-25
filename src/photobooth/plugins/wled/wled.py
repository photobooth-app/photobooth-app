import json
import logging
import threading
import time
from contextlib import closing
from enum import Enum
from queue import Empty, Full, Queue

import serial
from statemachine import Event, State

from ...utils.resilientthread import ResilientThread
from .. import hookimpl
from ..base_plugin import BasePlugin
from .config import WledConfig

logger = logging.getLogger(__name__)


# these presets are set on WLED module to control lights:
class WledPreset(Enum):
    STANDBY = 1  # int number is sent to wled module
    THRILL = 2
    SHOOT = 3
    RECORD = 4

    # new in v9 - intended to use with a matrix ws2812 module (like 4x4) to display arrows directing to the lens of the according camera
    THRILL_STILL = 20
    THRILL_VIDEO = 21
    THRILL_MULTICAM = 22


class Wled(BasePlugin[WledConfig]):
    def __init__(self):
        super().__init__()

        self._config: WledConfig = WledConfig()

        self._thread: ResilientThread | None = None
        self._service_ready: threading.Event = threading.Event()

        # None means there is no wled service running that could process external triggers.
        self._queue: Queue[WledPreset] | None = None

    def __str__(self):
        return f"WLED ({self._config.common.serial_port})"

    @hookimpl
    def start(self):
        """To start the service"""

        if not self._config.common.enabled:
            logger.info("WledService disabled")
            return

        # check for empty port fails here in start. that means the service is not started
        # and there are no log messages permanently about the false config.
        # but maybe it's better to log this cyclic to show the user there is a mistake in the config?
        if not self._config.common.serial_port:
            logger.warning("WLED plugin enabled but given serial port is empty. Define a valid port!")
            return

        if not self._thread:
            self._thread = ResilientThread(name=str(self), target=self._connect_and_serve)
            self._thread.start()

    @hookimpl
    def stop(self):
        """To stop the service"""

        if self._thread:
            self._thread.stop()
            self._thread = None

    def wait_until_ready(self, timeout: float = 5) -> bool:
        return self._service_ready.wait(timeout=timeout)

    @hookimpl
    def sm_on_enter_state(self, source: State, target: State, event: Event):
        if target.id == "finished":
            self.send_preset(WledPreset.STANDBY)

    @hookimpl
    def acq_thrill(self):
        if not self._config.common.use_separate_thrill_presets:
            self.send_preset(WledPreset.THRILL)

    @hookimpl
    def acq_thrill_still(self):
        if self._config.common.use_separate_thrill_presets:
            self.send_preset(WledPreset.THRILL_STILL)

    @hookimpl
    def acq_thrill_video(self):
        if self._config.common.use_separate_thrill_presets:
            self.send_preset(WledPreset.THRILL_VIDEO)

    @hookimpl
    def acq_thrill_multicam(self):
        if self._config.common.use_separate_thrill_presets:
            self.send_preset(WledPreset.THRILL_MULTICAM)

    @hookimpl
    def acq_before_get_still(self):
        self.send_preset(WledPreset.SHOOT)

    @hookimpl
    def acq_before_get_multicam(self):
        self.send_preset(WledPreset.SHOOT)

    @hookimpl
    def acq_before_get_video(self):
        self.send_preset(WledPreset.RECORD)

    @hookimpl
    def acq_after_shot(self):
        self.send_preset(WledPreset.STANDBY)

    def send_preset(self, preset: WledPreset):
        # print(f"\n\n{preset.value} {preset.name}\n")

        queue = self._queue  # read once, the service thread removes it if the module is lost
        if queue is None:
            # no queue, request ignored.
            return

        try:
            queue.put_nowait(preset)
        except Full:
            logger.warning("the queue to send wled presets is full, maybe the service died?")

    def device_init(self) -> serial.Serial:
        """open the port and make sure a WLED module answers on it"""
        try:
            ser = serial.Serial(
                port=self._config.common.serial_port,
                baudrate=115200,
                bytesize=8,
                timeout=1,
                write_timeout=1,
                stopbits=serial.STOPBITS_ONE,
                rtscts=False,
                dsrdtr=False,
            )

        except serial.SerialException as exc:
            logger.critical(f"failed to open WLED module, ESP flashed and correct serial port set in config? {exc}")
            raise RuntimeError(f"WLED module connection failed, error {exc}") from exc

        try:
            # ask WLED module for version (format: WLED YYYYMMDD)
            try:
                ser.write(b"v")
            except serial.SerialTimeoutException as exc:
                logger.critical(f"error sending request to identify WLED module - wrong port? {exc}")
                raise RuntimeError("fail to write identify request to WLED module") from exc

            # readline blocks for timeout seconds (set to 1sec on init), afterwards fails
            wled_response = ser.readline(32)
            if wled_response == b"":  # \n is missing, which indicates a timeout
                # timeout is defined by response being empty
                logger.critical("WLED device did not respond during setup. Check device and connections!")
                raise TimeoutError("no answer from serial WLED device received within timeout")

            try:
                # indicates WLED module found:
                wled_detected = "WLED" in wled_response.decode("ascii").strip()
            except UnicodeDecodeError as exc:
                logger.critical(f"message from WLED module not understood {exc} {wled_response}")
                raise RuntimeError("failed to identify WLED device, maybe wrong port chosen?") from exc

            logger.info(f"WLED detected: {'yes' if wled_detected else 'no'}, version response: {wled_response}")

            if not wled_detected:
                raise OSError("the wled module could not initialize properly, checks logs and module.")
        except Exception:
            ser.close()
            raise

        return ser

    def _connect_and_serve(self, thread: ResilientThread):
        with closing(self.device_init()) as port:
            thread.connected()
            self._serve(port, thread)

    def _serve(self, port: serial.Serial, thread: ResilientThread):
        # add very little time to give wled module and serial connection everything is settled
        thread.wait(0.2)

        # on run always reset to start with a clear queue
        queue = self._queue = Queue(maxsize=3)

        try:
            self.send_preset(WledPreset.STANDBY)
            self._service_ready.set()

            while not thread.stopped():
                try:
                    preset = queue.get(timeout=0.2)
                except Empty:
                    continue

                port.write(json.dumps({"ps": preset.value}).encode())

                # add a small delay after every write so wled can settle and on fast changes the LED effect is at least
                # visible for a short time.
                time.sleep(0.25)
        finally:
            # a thread left behind must not take away the queue of its successor
            if self._queue is queue:
                self._service_ready.clear()
                self._queue = None
