"""
A wifi enabled Olympus camera, controlled via the olympuswifi library (https://olympus-wifi.readthedocs.io).

The camera is its own wifi access point, normally reachable at 192.168.0.10. Commands are HTTP requests,
the live view is MJPEG over RTP sent to a local UDP port.
"""

import logging
import queue
import re
import socket
import time
from pathlib import Path

import requests
from olympuswifi.camera import OlympusCamera, ResultError
from olympuswifi.lvreceiver import LiveViewReceiver

from ...utils.exceptions import CaptureFailed
from ..camera.driver import CameraDriver, JpegPicture, Mode, Picture
from ..config.groups.cameras import GroupCameraOlympus

logger = logging.getLogger(__name__)


class Camera(OlympusCamera):
    """OlympusCamera with an address to choose and timeouts for every request, the library has neither."""

    TIMEOUT = 5.0  # seconds to connect, and between bytes received

    def __init__(self, ip: str):
        ip = ip.strip()  # easily copied along into the settings
        # set before the constructor of the library, it contacts the camera already
        self.URL_PREFIX = f"http://{ip}/"
        self.HEADERS = {**OlympusCamera.HEADERS, "Host": ip}
        super().__init__()

    def send_command(self, command: str, **args) -> requests.Response:
        """all commands used by this app are GET requests"""
        self.check_valid_command(command, args)
        response = requests.get(f"{self.URL_PREFIX}{command}.cgi", headers=self.HEADERS, params=args, timeout=self.TIMEOUT)

        if response.status_code not in (requests.codes.ok, requests.codes.accepted):
            raise ResultError(f"Error #{response.status_code} for url '{response.url}'", response)

        return response

    def download_image(self, dir: str, timeout: float = 20.0) -> bytes:
        """timeout for the whole transfer"""
        deadline = time.monotonic() + timeout
        chunks = []

        with requests.get(self.URL_PREFIX + dir[1:], headers=self.HEADERS, timeout=self.TIMEOUT, stream=True) as response:
            response.raise_for_status()
            for chunk in response.iter_content(64 * 1024):
                if time.monotonic() > deadline:
                    raise TimeoutError(f"download of {dir} did not finish within {timeout}s")
                chunks.append(chunk)

        return b"".join(chunks)


def select_liveview_quality(camera: OlympusCamera) -> str:
    """
    The highest liveview resolution the camera advertises in the description of the switch_cammode command.
    Falls back to the library default (0640x0480) if the list cannot be read.
    """
    try:
        args = camera.get_commands()["switch_cammode"].args
        resolutions = [option for option in args["mode"]["rec"]["lvqty"] if re.fullmatch(r"\d+x\d+", option)]  # ty: ignore[not-subscriptable]
    except (AttributeError, KeyError, TypeError):
        resolutions = []

    return max(resolutions, key=lambda res: int(res.split("x")[0]) * int(res.split("x")[1]), default=OlympusCamera.DEFAULT_RES)


class OlympusDriver(CameraDriver):
    file_prefix = "olympus"
    stream_for_stills = False  # the wifi is better used for the photos if nobody watches

    LIVEVIEW_ATTEMPTS = 10  # the camera refuses while it is busy, e.g. right after a photo
    RETRY_PAUSE = 0.5
    LIVEVIEW_STALL_TIMEOUT = 5.0  # seconds without frames until the live view is requested again
    MIN_FRAME_INTERVAL = 0.055  # about 15 frames per second are enough
    CAPTURE_POLL_EARLY = 0.3  # an additional early look for the new image delivers fast ones sooner
    CAPTURE_POLL_INTERVAL = 0.8
    MAX_BUSY_POLLS = 5  # then the camera is connected again

    def __init__(self, config: GroupCameraOlympus):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraOlympus = config
        # polling and downloading a photo over wifi takes a while
        self.capture_timeout = self.call_timeout = max(60.0, config.capture_timeout + config.download_timeout + 30.0)

        self._camera: Camera | None = None
        self._lvqty = OlympusCamera.DEFAULT_RES
        # set while the live view is streaming
        self._socket: socket.socket | None = None
        self._frames: queue.SimpleQueue = queue.SimpleQueue()
        self._receiver = LiveViewReceiver(self._frames)  # only used to assemble the packets
        self._last_frame = 0.0
        self._last_published = 0.0
        self._preview_after = 0.0

    def open(self):
        self._camera = self._connect()

    def close(self):
        camera, self._camera = self._camera, None
        streaming = self._socket is not None
        self._close_socket()

        if camera and streaming:
            # sent directly: the library keeps a lock if a command failed before, and would wait for it
            camera.send_command("exec_takemisc", com="stopliveview")
            camera.send_command("switch_cammode", mode="play")

    def set_mode(self, mode: Mode):
        if mode is Mode.STANDBY:
            self._stop_liveview()
        elif mode is Mode.PREVIEW and not self._socket:
            time.sleep(max(0, self._preview_after - time.monotonic()))
            self._start_liveview()

    def read_preview(self, timeout: float) -> Picture | None:
        assert self._socket
        deadline = time.monotonic() + timeout

        while (remaining := deadline - time.monotonic()) > 0:
            self._socket.settimeout(remaining)
            try:
                self._receiver.process_packet(self._socket.recv(4096))
            except TimeoutError:
                break
            except (AssertionError, IndexError):
                continue  # not a packet of the live view

            if self._frames.empty():
                continue

            frame = self._frames.get()
            self._last_frame = time.monotonic()
            if self._last_frame - self._last_published >= self.MIN_FRAME_INTERVAL:
                self._last_published = self._last_frame
                return JpegPicture(frame.jpeg)

        if time.monotonic() - self._last_frame > self.LIVEVIEW_STALL_TIMEOUT:
            logger.warning("the live view stalled, requesting it again")
            self._stop_liveview()
            self._start_liveview()

        return None

    def capture_still(self, view: int) -> Picture:
        assert self._camera

        # several models fire the shutter only while the live view is running
        if not self._socket:
            self._start_liveview()

        before = {image.file_name for image in self._camera.list_images()}
        logger.info("triggering the shutter")
        self._camera.take_picture()

        # the camera has less to do without the live view
        try:
            self._stop_liveview()
        except Exception as exc:
            logger.warning(f"could not stop the live view: {exc}")
            self._camera = self._connect()

        try:
            file_name = self._wait_for_new_image(before)
            logger.info(f"downloading {file_name}")
            assert self._camera
            data = self._camera.download_image(file_name, timeout=self._config.download_timeout)
        finally:
            self._preview_after = time.monotonic() + self._config.camera_settle_after_capture

        return JpegPicture(data, view=view)

    def _connect(self) -> Camera:
        camera = Camera(self._config.device_ip)

        info = camera.get_camera_info()
        if not info or "model" not in info:
            raise ConnectionError(f"Olympus camera did not answer on {self._config.device_ip}. Is the camera in wifi mode?")

        self._lvqty = select_liveview_quality(camera)
        logger.info(f"Connected to Olympus {info['model']} on {self._config.device_ip}.")

        return camera

    def _start_liveview(self):
        for attempt in range(1, self.LIVEVIEW_ATTEMPTS + 1):
            try:
                assert self._camera
                # the port needs to be bound before the camera is told to send
                self._open_socket()
                self._camera.start_liveview(self._config.liveview_port, self._lvqty)
                break
            except Exception as exc:
                self._close_socket()
                if attempt == self.LIVEVIEW_ATTEMPTS:
                    raise

                logger.debug(f"could not start the live view ({attempt}/{self.LIVEVIEW_ATTEMPTS}): {exc}")
                time.sleep(self.RETRY_PAUSE)
                self._camera = self._connect()  # the library cannot be used anymore after a failed command

        self._last_frame = time.monotonic()

    def _stop_liveview(self):
        self._close_socket()
        if self._camera:
            self._camera.stop_liveview()  # does nothing if not streaming

    def _open_socket(self):
        self._receiver.init_frame(valid=False)
        while not self._frames.empty():
            self._frames.get()

        self._socket = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)  # a frame is many packets
        self._socket.bind(("", self._config.liveview_port))

    def _close_socket(self):
        if self._socket:
            self._socket.close()
            self._socket = None

    def _wait_for_new_image(self, before: set[str]) -> str:
        """file name of the image that appeared on the card after the shutter fired"""
        start = time.monotonic()
        deadline = start + self._config.capture_timeout
        polls = 0
        busy = 0

        while time.monotonic() < deadline:
            if polls == 0:
                delay = self.CAPTURE_POLL_EARLY
            elif polls == 1:
                delay = max(0.0, start + self.CAPTURE_POLL_INTERVAL - time.monotonic())  # the early look does not postpone
            else:
                delay = self.CAPTURE_POLL_INTERVAL
            polls += 1
            time.sleep(delay)

            try:
                assert self._camera
                images = self._camera.list_images()
            except Exception as exc:
                if polls > 1:  # it's fine if the camera is still busy during the early look
                    busy += 1
                logger.debug(f"list_images during capture failed ({busy}): {exc}")

                # the camera may be stuck in a mode refusing to list, a new connection sets the mode again
                if busy >= self.MAX_BUSY_POLLS:
                    busy = 0
                    logger.warning("camera stays busy after the photo, connecting again")
                    try:
                        self._camera = self._connect()
                    except Exception as connect_exc:
                        logger.warning(f"camera not reachable: {connect_exc}")
                continue

            busy = 0
            added = [image for image in images if image.file_name not in before and Path(image.file_name).suffix.lower() in (".jpg", ".jpeg")]
            if added:
                # the most recent one: robust to RAW+JPEG and to files reported out of order
                return max(added, key=lambda image: (image.date_time, image.file_name)).file_name

        raise CaptureFailed(f"no new image appeared within {self._config.capture_timeout:.1f}s")
