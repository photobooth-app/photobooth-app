"""
Cameras of several wigglecam nodes on the network. Each node streams its live view and answers a trigger with a photo.
"""

import logging
import time
import uuid
from pathlib import Path

import pynng
from wigglecam.dto import ImageMessage

from ... import DATABASE_PATH
from ...utils.exceptions import CameraConfigError, CaptureFailed
from ..camera.driver import CameraDriver, JpegPicture, Mode, Picture
from ..config.groups.cameras import GroupCameraWigglecam

logger = logging.getLogger(__name__)
CALIBRATION_DATA_PATH = Path(DATABASE_PATH, "multicam_calibration_data")

# ports of a node, counted from its base port
PORT_TRIGGER = 0
PORT_LORES = 1
PORT_HIRES = 2


class WigglecamDriver(CameraDriver):
    file_prefix = "wigglecam"
    CONNECT_TIMEOUT = 5.0  # seconds to reach all nodes, tried again later otherwise
    RESULT_TIMEOUT = 3.0  # seconds to wait for the next photo of a node after the trigger

    def __init__(self, config: GroupCameraWigglecam):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraWigglecam = config
        # a view per node, the device id of a node is its position in the list
        self.num_views = len(config.devices)
        self.still_view = config.index_cam_stills
        self.video_view = config.index_cam_video

        self._trigger: pynng.Pub0 | None = None
        self._lores: pynng.Sub0 | None = None  # set while streaming
        self._hires: pynng.Sub0 | None = None

    def open(self):
        if self.still_view not in range(self.num_views):
            raise CameraConfigError(f"The node for photos on index {self.still_view} is not in the list of nodes!")
        if self.video_view not in range(self.num_views):
            raise CameraConfigError(f"The node for video on index {self.video_view} is not in the list of nodes!")

        self._trigger = pynng.Pub0()
        self._trigger.tcp_nodelay = True  # trigger shall send immediately, no msg queueing
        self._dial(self._trigger, PORT_TRIGGER)

        self._hires = self._subscriber(PORT_HIRES, self.RESULT_TIMEOUT)

        # a trigger sent before the nodes are connected would be lost
        self._wait_connected(self._trigger, self._hires)

    def close(self):
        self._stop_stream()

        if self._trigger:
            self._trigger.close()
            self._trigger = None
        if self._hires:
            self._hires.close()
            self._hires = None

    def set_mode(self, mode: Mode):
        if mode is Mode.STANDBY:
            # without a subscriber the nodes do not send their streams
            self._stop_stream()
        elif mode is Mode.PREVIEW and not self._lores:
            self._lores = self._subscriber(PORT_LORES, 1.0)

    def read_preview(self, timeout: float) -> Picture | None:
        assert self._lores
        self._lores.recv_timeout = int(timeout * 1000)

        try:
            msg = ImageMessage.from_bytes(self._lores.recv())
        except pynng.exceptions.Timeout:
            return None
        except Exception as exc:
            logger.warning(f"error receiving a preview frame: {exc}")
            return None

        if msg.device_id not in range(self.num_views):
            logger.warning(f"unexpected lores device_id {msg.device_id} (configured {self.num_views} nodes), ignored")
            return None

        return JpegPicture(msg.jpg_bytes, view=msg.device_id)

    def capture_still(self, view: int) -> Picture:
        # the nodes take photos all together
        return self.capture_multicam()[view]

    def capture_multicam(self) -> list[Picture]:
        """trigger all nodes and collect their photos, ordered like the list of nodes"""
        assert self._trigger and self._hires

        job_uuid = uuid.uuid4()
        self._trigger.send(job_uuid.bytes)
        logger.info(f"triggered still capture, waiting for results... (job id: {job_uuid})")

        results: dict[int, Picture] = {}
        timestamps: dict[int, int] = {}

        while len(results) < self.num_views:
            try:
                msg = ImageMessage.from_bytes(self._hires.recv())
            except pynng.exceptions.Timeout:
                missing = sorted(set(range(self.num_views)) - results.keys())
                raise CaptureFailed(f"no photo received from the nodes {missing}") from None

            if msg.job_id != job_uuid:
                logger.warning(f"old job result received, expected {job_uuid=}, decoded {msg.device_id=}, {msg.job_id=}")
            elif msg.device_id not in range(self.num_views):
                logger.warning(f"unexpected device_id {msg.device_id} result received, ignored! Expected 0 to {self.num_views - 1}.")
            elif msg.device_id in results:
                logger.warning(f"duplicate device_id {msg.device_id} result received, ignored! Maybe wrong configuration?")
            else:
                results[msg.device_id] = JpegPicture(msg.jpg_bytes, view=msg.device_id)
                timestamps[msg.device_id] = msg.timestamp

        logger.info(f"timestamps of received images: {timestamps}")

        return [results[view] for view in range(self.num_views)]

    def _stop_stream(self):
        if self._lores:
            self._lores.close()
            self._lores = None

    def _subscriber(self, port_offset: int, recv_timeout: float) -> pynng.Sub0:
        socket = pynng.Sub0()
        socket.subscribe(b"")
        socket.recv_timeout = int(recv_timeout * 1000)
        socket.recv_max_size = 0  # 0 indicates indefinite max_size, otherwise >1MB is silently ignored
        self._dial(socket, port_offset)

        return socket

    def _dial(self, socket: pynng.Socket, port_offset: int):
        def cb_connected(pipe: pynng.Pipe):
            logger.debug(f"Connected to wigglecam node: {pipe.url}")

        socket.tcp_keepalive = True  # after several hours network connection could be dropped without data
        socket.add_post_pipe_connect_cb(cb_connected)
        for node in self._config.devices:
            socket.dial(f"tcp://{node.address}:{node.base_port + port_offset}", block=False)

    def _wait_connected(self, *sockets: pynng.Socket):
        deadline = time.monotonic() + self.CONNECT_TIMEOUT

        while any(len(socket.pipes) < self.num_views for socket in sockets):
            if time.monotonic() > deadline:
                connected = min(len(socket.pipes) for socket in sockets)
                raise RuntimeError(f"only {connected} of {self.num_views} wigglecam nodes are connected")

            time.sleep(0.05)
