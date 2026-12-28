"""
Cameras of several wigglecam nodes on the network. Each node streams its live view and answers a trigger with a photo.
"""

import logging
import threading
import time
import uuid
from collections import deque
from pathlib import Path

import pynng
from wigglecam.dto import FrameMessage, ImageMessage, TriggerMessage

from ... import DATABASE_PATH
from ...utils.exceptions import CameraConfigError, CaptureFailed
from ..camera.driver import CameraDriver, JpegPicture, Mode, Picture
from ..config.groups.cameras import GroupCameraWigglecam, WigglecamNodes

logger = logging.getLogger(__name__)
CALIBRATION_DATA_PATH = Path(DATABASE_PATH, "multicam_calibration_data")

# ports of a node, counted from its base port
PORT_TRIGGER = 0
PORT_LORES = 1
PORT_HIRES = 2
PORT_FRAMES = 3


class FrameTimes:
    """Tells the nodes which frame to use for a photo.

    The nodes synchronize their frames, but a trigger that arrives between the start of a frame on one node and the start on
    another one would give photos that are a whole frame apart. The nodes report every frame, so a point in time right between
    two frames can be sent along with the trigger. The clocks of the nodes need to agree with each other only, not with the
    clock of this computer.
    """

    MAX_AGE = 2_000_000_000  # ns, a node that did not report a frame for longer is gone
    LEAD = 10_000_000  # ns until the trigger arrived on all nodes

    def __init__(self, num_nodes: int):
        self._num_nodes = num_nodes
        self._lock = threading.Lock()
        self._latest: dict[int, tuple[FrameMessage, int]] = {}
        self._clock_offsets: dict[int, deque[int]] = {}  # clocks of the nodes compared to the clock here

    def add(self, frame: FrameMessage, received: int):
        """received is the time.monotonic_ns when the message arrived"""
        with self._lock:
            self._latest[frame.device_id] = (frame, received)
            self._clock_offsets.setdefault(frame.device_id, deque(maxlen=8)).append(frame.sent - received)

    def missing_nodes(self, now: int, max_age: int = MAX_AGE) -> list[int]:
        """nodes that do not deliver frames, now is a time.monotonic_ns"""
        with self._lock:
            return [i for i in range(self._num_nodes) if i not in self._latest or now - self._latest[i][1] > max_age]

    def capture_after(self, now: int) -> int:
        """The nodes shall use the first frame that starts after the returned point in time. It is exposed after now, which is
        a time.monotonic_ns. All nodes need to have reported a frame."""
        with self._lock:
            frames = [self._latest[device_id][0] for device_id in range(self._num_nodes)]
            # all others follow the server. Without one the nodes are not synchronized and any is as good as the others
            reference = next((frame for frame in frames if frame.is_sync_server), frames[0])
            # a message that took longer lets the clock of the node appear late
            now_on_node = now + max(self._clock_offsets[reference.device_id])

        # the timestamp of a frame is the end of its exposure
        earliest = now_on_node + self.LEAD + max(frame.exposure_time for frame in frames)
        frames_ahead = -((reference.timestamp - earliest) // reference.frame_duration)

        return reference.timestamp + frames_ahead * reference.frame_duration - reference.frame_duration // 2


class WigglecamDriver(CameraDriver):
    file_prefix = "wigglecam"
    can_preview_in_still_mode = True
    CONNECT_TIMEOUT = 5.0  # seconds to reach all nodes, tried again later otherwise
    RESULT_TIMEOUT = 3.0  # seconds to wait for the next photo of a node after the trigger
    MAX_SPREAD = 20_000_000  # ns between the first and the last photo to consider them taken at the same time
    REDIAL_INTERVAL = 5.0  # seconds between the attempts to reach a silent node again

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
        self._frames: pynng.Sub0 | None = None
        self._frame_times = FrameTimes(self.num_views)
        # by port: a socket and its connection to each node
        self._connections: dict[int, tuple[pynng.Socket, list[pynng.Dialer]]] = {}
        self._redialed: dict[int, float] = {}  # silent node: time.monotonic of the last attempt to reach it

    def open(self):
        if self.still_view not in range(self.num_views):
            raise CameraConfigError(f"The node for photos on index {self.still_view} is not in the list of nodes!")
        if self.video_view not in range(self.num_views):
            raise CameraConfigError(f"The node for video on index {self.video_view} is not in the list of nodes!")

        self._connections, self._redialed = {}, {}
        self._trigger = pynng.Pub0()
        self._trigger.tcp_nodelay = True  # trigger shall send immediately, no msg queueing
        self._dial(self._trigger, PORT_TRIGGER)

        self._hires = self._subscriber(PORT_HIRES, self.RESULT_TIMEOUT)

        self._frames = self._subscriber(PORT_FRAMES, None)
        self._frame_times = FrameTimes(self.num_views)
        threading.Thread(target=self._receive_frames, args=(self._frames, self._frame_times), name="wigglecam_frames", daemon=True).start()

        # a trigger sent before the nodes are connected would be lost
        self._wait_ready(self._trigger, self._hires)

    def close(self):
        self._stop_stream()

        if self._trigger:
            self._trigger.close()
            self._trigger = None
        if self._hires:
            self._hires.close()
            self._hires = None
        if self._frames:
            self._frames.close()  # ends the thread
            self._frames = None

    def set_mode(self, mode: Mode):
        if mode is Mode.STANDBY:
            # without a subscriber the nodes do not send their streams
            self._stop_stream()
        elif not self._lores:  # STILL as well, the live view goes on during a countdown
            self._lores = self._subscriber(PORT_LORES, 1.0)

    def read_preview(self, timeout: float) -> Picture | None:
        assert self._lores

        self._redial_silent_nodes()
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

        self._redial_silent_nodes()  # without a live view nothing else would do that
        now = time.monotonic_ns()
        if missing := self._frame_times.missing_nodes(now):
            raise CaptureFailed(f"no frames received from the nodes {missing}")

        job_uuid = uuid.uuid4()
        capture_after = self._frame_times.capture_after(now)
        self._trigger.send(TriggerMessage(job_uuid, capture_after).to_bytes())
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
        self._check_simultaneous(timestamps)

        return [results[view] for view in range(self.num_views)]

    def _check_simultaneous(self, timestamps: dict[int, int]):
        first = min(timestamps.values())
        if max(timestamps.values()) - first > self.MAX_SPREAD:
            delays = {device_id: round((timestamp - first) / 1e6) for device_id, timestamp in sorted(timestamps.items())}
            logger.warning(f"photos not taken at the same time or the clocks of the nodes differ, milliseconds after the first one: {delays}")

    @staticmethod
    def _receive_frames(socket: pynng.Sub0, frame_times: FrameTimes):
        while True:
            try:
                data = socket.recv()
            except pynng.exceptions.NNGException:
                return  # closed

            try:
                frame_times.add(FrameMessage.from_bytes(data), time.monotonic_ns())
            except Exception as exc:
                logger.warning(f"error receiving a frame message: {exc}")

    def _redial_silent_nodes(self):
        """
        A node that lost power or network does not close its connections, so nng keeps waiting on them and only new connections
        reach it again. The other nodes are not touched, their live view goes on.
        """
        now = time.monotonic()
        silent = self._frame_times.missing_nodes(time.monotonic_ns(), int(self.stall_timeout * 1e9))

        for node in self._redialed.keys() - set(silent):
            logger.info(f"node {node} sends frames again")
            del self._redialed[node]

        for node in silent:
            last_attempt = self._redialed.get(node)
            if last_attempt is not None and now - last_attempt < self.REDIAL_INTERVAL:
                continue
            if last_attempt is None:
                logger.warning(f"node {node} sent no frames for {self.stall_timeout:.0f}s, connecting it again until it does")
            self._redialed[node] = now

            for port_offset, (socket, dialers) in self._connections.items():
                dialers[node].close()
                dialers[node] = self._dial_node(socket, self._config.devices[node], port_offset)

    def _stop_stream(self):
        if self._lores:
            self._connections.pop(PORT_LORES, None)
            self._lores.close()
            self._lores = None

    def _subscriber(self, port_offset: int, recv_timeout: float | None) -> pynng.Sub0:
        socket = pynng.Sub0()
        socket.subscribe(b"")
        socket.recv_timeout = -1 if recv_timeout is None else int(recv_timeout * 1000)
        socket.recv_max_size = 0  # 0 indicates indefinite max_size, otherwise >1MB is silently ignored
        self._dial(socket, port_offset)

        return socket

    def _dial(self, socket: pynng.Socket, port_offset: int):
        def cb_connected(pipe: pynng.Pipe):
            logger.debug(f"Connected to wigglecam node: {pipe.url}")

        socket.tcp_keepalive = True  # after several hours network connection could be dropped without data
        socket.add_post_pipe_connect_cb(cb_connected)
        self._connections[port_offset] = (socket, [self._dial_node(socket, node, port_offset) for node in self._config.devices])

    @staticmethod
    def _dial_node(socket: pynng.Socket, node: WigglecamNodes, port_offset: int) -> pynng.Dialer:
        return socket.dial(f"tcp://{node.address}:{node.base_port + port_offset}", block=False)

    def _wait_ready(self, *sockets: pynng.Socket):
        """wait until all nodes are connected and their cameras deliver frames"""
        deadline = time.monotonic() + self.CONNECT_TIMEOUT

        while any(len(socket.pipes) < self.num_views for socket in sockets) or self._frame_times.missing_nodes(time.monotonic_ns()):
            if time.monotonic() > deadline:
                connected = min(len(socket.pipes) for socket in sockets)
                if connected < self.num_views:
                    raise RuntimeError(f"only {connected} of {self.num_views} wigglecam nodes are connected")
                raise RuntimeError(f"no frames received from the nodes {self._frame_times.missing_nodes(time.monotonic_ns())}")

            time.sleep(0.05)
