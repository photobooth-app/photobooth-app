import logging
import subprocess
import sys
import uuid
from collections.abc import Generator
from unittest.mock import MagicMock

import piexif
import pynng
import pytest
from wigglecam.dto import ImageMessage

from photobooth.appconfig import appconfig
from photobooth.services.backends.wigglecam import WigglecamDriver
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

    def trigger(payload: bytes):
        hires_socket.recv.side_effect = answers(uuid.UUID(bytes=payload))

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

    assert driver.read_preview(1.0) is None
