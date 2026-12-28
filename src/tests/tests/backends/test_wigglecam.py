import itertools
import logging
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Generator
from unittest.mock import MagicMock

import piexif
import pynng
import pytest
from wigglecam.dto import FrameMessage, ImageMessage, TriggerMessage

from photobooth.appconfig import appconfig
from photobooth.services.backends.wigglecam import FrameTimes, WigglecamDriver
from photobooth.services.camera.driver import JpegPicture, Mode
from photobooth.services.config.groups.cameras import GroupCameraWigglecam, WigglecamNodes
from photobooth.utils.exceptions import CameraConfigError, CaptureFailed

from ..util import running_session, wait_until

logger = logging.getLogger(name=None)

PORTS = (5560, 5570)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture(scope="module")
def nodes() -> Generator[None]:
    """two wigglecam nodes with virtual cameras"""
    procs = [
        subprocess.Popen([sys.executable, "-m", "wigglecam", "--device-id", str(device_id), "--base-port", str(port)])
        for device_id, port in enumerate(PORTS)
    ]
    yield
    for proc in procs:
        proc.terminate()
        proc.wait()


def _config(ports: tuple[int, ...] = PORTS, **kwargs) -> GroupCameraWigglecam:
    devices = [WigglecamNodes(address="127.0.0.1", base_port=port) for port in ports]

    return GroupCameraWigglecam(devices=devices, **kwargs)


def test_preview_and_photos_of_all_nodes(nodes):
    driver = WigglecamDriver(_config(orientation="6: 90°", index_cam_stills=1))

    with running_session(driver) as (session, loop):
        for view in (0, 1, None):
            assert loop.run(session.next_frame(view, None, 5.0), timeout=8).data

        still = loop.run(session.capture_still(None), timeout=10)
        multicam = loop.run(session.capture_multicam(), timeout=10)
        try:
            assert "wigglecam_subdevice1" in still.name
            assert [path.name.split("_wigglecam_")[1].split("_")[0] for path in multicam] == ["subdevice0", "subdevice1"]
            assert piexif.load(str(still))["0th"][piexif.ImageIFD.Orientation] == 6
        finally:
            for path in [still, *multicam]:
                path.unlink()


def test_photos_of_all_nodes_are_the_same_frame(nodes, monkeypatch: pytest.MonkeyPatch):
    checked: list[dict[int, int]] = []
    driver = WigglecamDriver(_config())
    monkeypatch.setattr(driver, "_check_simultaneous", checked.append)

    driver.open()
    try:
        for _ in range(5):
            driver.capture_multicam()
    finally:
        driver.close()

    assert len(checked) == 5
    assert all(timestamps[0] == timestamps[1] for timestamps in checked)


def test_countdown_from_standby_shows_the_live_view(nodes):
    driver = WigglecamDriver(_config())

    with running_session(driver) as (session, loop):
        session.request_mode(Mode.STANDBY)
        assert wait_until(lambda: session.stats().mode == "standby")
        session.prepare_still()

        assert loop.run(session.next_frame(None, None, 5.0), timeout=8).data
        assert session.stats().mode == "still"


def test_standby_stops_the_streams(nodes):
    driver = WigglecamDriver(_config())

    with running_session(driver) as (session, loop):
        loop.run(session.next_frame(None, None, 5.0), timeout=8)
        session.request_mode(Mode.STANDBY)
        assert wait_until(lambda: session.stats().mode == "standby")
        assert driver._lores is None

        assert loop.run(session.next_frame(None, None, 5.0), timeout=8).data


def test_unreachable_node_is_an_error():
    driver = WigglecamDriver(_config(ports=(5590,)))
    driver.CONNECT_TIMEOUT = 0.2

    with pytest.raises(RuntimeError, match="only 0 of 1"):
        driver.open()
    driver.close()
    driver.close()  # closing twice is fine


@pytest.mark.parametrize("config", [GroupCameraWigglecam(devices=[]), _config(index_cam_stills=2), _config(index_cam_video=2)])
def test_illegal_indexes(config: GroupCameraWigglecam):
    with pytest.raises(CameraConfigError):
        WigglecamDriver(config).open()


def test_views_are_set_up_as_configured():
    driver = WigglecamDriver(_config(ports=(1, 2, 3), index_cam_stills=2, index_cam_video=1))

    assert (driver.num_views, driver.still_view, driver.video_view) == (3, 2, 1)


def _driver_with_answers(answers) -> WigglecamDriver:
    """answers(job_id) returns what the hires socket receives after the trigger"""
    driver = WigglecamDriver(_config())
    trigger_socket, hires_socket = MagicMock(), MagicMock()
    driver._trigger = trigger_socket
    driver._hires = hires_socket
    now = time.monotonic_ns()
    for device_id in (0, 1):
        driver._frame_times.add(_frame(device_id, now, now), received=now)

    def trigger(payload: bytes):
        hires_socket.recv.side_effect = answers(TriggerMessage.from_bytes(payload).job_id)

    trigger_socket.send.side_effect = trigger

    return driver


def _message(device_id: int, job_id: uuid.UUID, data: bytes) -> bytes:
    return ImageMessage(device_id=device_id, job_id=job_id, timestamp=1, jpg_bytes=data).to_bytes()


def test_photos_are_ordered_and_foreign_results_ignored():
    driver = _driver_with_answers(
        lambda job_id: [
            _message(1, uuid.uuid4(), b"old job"),
            _message(99, job_id, b"unknown node"),
            _message(1, job_id, b"cam1"),
            _message(1, job_id, b"duplicate"),
            _message(0, job_id, b"cam0"),
        ]
    )

    assert [picture.to_jpeg() for picture in driver.capture_multicam()] == [b"cam0", b"cam1"]
    still = driver.capture_still(1)
    assert isinstance(still, JpegPicture)
    assert (still.view, still.data) == (1, b"cam1")


def test_missing_photo_fails_the_capture():
    driver = _driver_with_answers(lambda job_id: [_message(0, job_id, b"cam0"), pynng.exceptions.Timeout("timeout", 0)])

    with pytest.raises(CaptureFailed, match=r"\[1\]"):
        driver.capture_multicam()


@pytest.mark.parametrize("received", [b"not a message", _message(7, uuid.uuid4(), b"unknown node"), pynng.exceptions.Timeout("timeout", 0)])
def test_unusable_preview_message_is_skipped(received):
    driver = WigglecamDriver(_config())
    driver._lores = MagicMock()
    driver._lores.recv.side_effect = [received]
    driver._frames = MagicMock(pipes=[])

    assert driver.read_preview(1.0) is None


class _Link:
    """between driver and a node, to cut the connections like a node losing power: they stay open, but nothing arrives anymore"""

    def __init__(self, port: int, node_port: int):
        self.powered = True  # without, new connections are closed right away
        self._connections: list[threading.Event] = []  # set once cut
        self._closed = threading.Event()
        self._threads = [threading.Thread(target=self._accept, args=(port + offset, node_port + offset)) for offset in range(4)]

    def __enter__(self):
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *args):
        self._closed.set()
        self.cut()
        for thread in self._threads:
            thread.join()

    def cut(self):
        """the connections made until now, new ones work"""
        for connection in self._connections:
            connection.set()

    def _accept(self, port: int, node_port: int):
        with socket.create_server(("127.0.0.1", port)) as server:
            server.settimeout(0.05)
            while not self._closed.is_set():
                try:
                    driver_side, _ = server.accept()
                except TimeoutError:
                    continue
                driver_side.settimeout(None)
                if not self.powered:
                    driver_side.close()
                    continue
                try:
                    node_side = socket.create_connection(("127.0.0.1", node_port))
                except ConnectionRefusedError:
                    driver_side.close()  # the node does not listen yet, nng connects again
                    continue
                cut = threading.Event()
                self._connections.append(cut)
                for source, target in ((driver_side, node_side), (node_side, driver_side)):
                    threading.Thread(target=self._forward, args=(source, target, cut), daemon=True).start()

    @staticmethod
    def _forward(source: socket.socket, target: socket.socket, cut: threading.Event):
        try:
            while data := source.recv(65536):
                if not cut.is_set():
                    target.sendall(data)
            target.close()
        except OSError:
            pass


def _read_live_view(driver: WigglecamDriver, seconds: float) -> dict[int, list[float]]:
    """when the pictures of each node arrived"""
    times: dict[int, list[float]] = {0: [], 1: []}
    until = time.monotonic() + seconds

    while time.monotonic() < until:
        if picture := driver.read_preview(0.1):
            assert picture.view is not None
            times[picture.view].append(time.monotonic())

    return times


def _longest_gap(start: float, times: list[float]) -> float:
    return max(later - earlier for earlier, later in itertools.pairwise([start, *times, time.monotonic()]))


@pytest.mark.parametrize("live_view", [True, False], ids=["live view", "photos only"])
def test_only_a_silent_node_is_connected_again(nodes, live_view: bool):
    with _Link(5580, PORTS[1]) as link:
        driver = WigglecamDriver(_config(ports=(PORTS[0], 5580)))
        driver.stall_timeout, driver.REDIAL_INTERVAL = 1.0, 0.5
        driver.open()
        try:
            if live_view:
                driver.set_mode(Mode.PREVIEW)
                assert all(_read_live_view(driver, 0.5).values())

            link.cut()
            cut_at = time.monotonic()

            if live_view:
                times = _read_live_view(driver, 3.0)
                assert _longest_gap(cut_at, times[0]) < driver.stall_timeout  # the other node is not disturbed
                # silent until connected again. Shorter than the stall_timeout, which counts from its last frame before the cut.
                assert _longest_gap(cut_at, times[1]) > driver.stall_timeout / 2
                assert times[1][-1] > time.monotonic() - driver.stall_timeout  # and the cut one is back
            else:
                link.powered = False  # gone for this photo, however fast the driver connects again
                time.sleep(1.5)
                with pytest.raises(CaptureFailed, match=r"\[1\]"):
                    driver.capture_multicam()
                link.powered = True
                trigger, hires = driver._trigger, driver._hires
                assert trigger and hires
                assert wait_until(lambda: not driver._frame_times.missing_nodes(time.monotonic_ns()))
                assert wait_until(lambda: len(trigger.pipes) == len(hires.pipes) == 2)

            assert len(driver.capture_multicam()) == 2
        finally:
            driver.close()


MS = 1_000_000


def _frame(device_id: int, timestamp: int, sent: int, server: int | None = 0) -> FrameMessage:
    return FrameMessage(device_id, device_id == server, timestamp, frame_duration=125 * MS, exposure_time=60 * MS, sent=sent)


def test_time_to_capture_is_between_two_frames():
    # the clock of the nodes is one hour ahead, frames start at multiples of 125 ms on it
    hour = 3_600_000 * MS
    times = FrameTimes(2)
    for device_id in (0, 1):
        times.add(_frame(device_id, timestamp=hour, sent=hour + 40 * MS), received=42 * MS)

    # exposed after now: 50 + 60 ms exposure + lead are within the next frame, 60 + 60 ms are not
    now = 50 * MS - 2 * MS  # the message took 2 ms
    assert times.capture_after(now) == hour + 125 * MS - 62_500_000
    assert times.capture_after(now + 10 * MS) == hour + 250 * MS - 62_500_000


def test_time_to_capture_without_synchronization():
    times = FrameTimes(2)
    times.add(_frame(0, timestamp=0, sent=0, server=None), received=0)
    times.add(_frame(1, timestamp=30 * MS, sent=0, server=None), received=0)

    assert times.capture_after(0) == 125 * MS - 62_500_000  # follows the first node


def test_nodes_without_frames_are_missing():
    times = FrameTimes(2)
    times.add(_frame(0, 0, 0), received=0)
    assert times.missing_nodes(MS) == [1]

    times.add(_frame(1, 0, 0), received=2 * FrameTimes.MAX_AGE)
    assert times.missing_nodes(2 * FrameTimes.MAX_AGE) == [0]


def test_capture_fails_at_once_if_a_node_is_gone():
    driver = _driver_with_answers(lambda job_id: [])
    driver._frame_times = FrameTimes(2)
    driver._frame_times.add(_frame(0, 0, 0), received=time.monotonic_ns())

    with pytest.raises(CaptureFailed, match=r"no frames received from the nodes \[1\]"):
        driver.capture_multicam()


@pytest.mark.parametrize(("second", "warned"), [(1 * MS, False), (125 * MS, True)])
def test_photos_a_frame_apart_are_logged(second: int, warned: bool, caplog: pytest.LogCaptureFixture):
    driver = _driver_with_answers(
        lambda job_id: [
            ImageMessage(0, b"cam0", job_id, timestamp=1000 * MS).to_bytes(),
            ImageMessage(1, b"cam1", job_id, timestamp=1000 * MS + second).to_bytes(),
        ]
    )

    driver.capture_multicam()

    assert ("not taken at the same time" in caplog.text) is warned
