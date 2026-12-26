import io
import logging
from collections.abc import Generator
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import requests
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.services.backends import olympus
from photobooth.services.backends.olympus import OlympusDriver, select_liveview_quality
from photobooth.services.camera.driver import Mode
from photobooth.services.config.groups.cameras import GroupCameraOlympus
from photobooth.utils.exceptions import CaptureFailed

from ..util import running_session, wait_until
from .olympus_fake import FakeOlympus, free_udp_port

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture()
def fake() -> Generator[FakeOlympus]:
    with FakeOlympus() as camera:
        yield camera


def _driver(fake: FakeOlympus, **kwargs) -> OlympusDriver:
    config = GroupCameraOlympus(device_ip=fake.address, liveview_port=free_udp_port(), camera_settle_after_capture=0, **kwargs)
    driver = OlympusDriver(config)
    driver.RETRY_PAUSE = 0.01

    return driver


def test_live_view_and_photos(fake: FakeOlympus):
    driver = _driver(fake, orientation="6: 90°")

    with running_session(driver) as (session, loop):
        first = loop.run(session.next_frame(None, None, 5.0), timeout=10)
        with Image.open(io.BytesIO(first.data)) as img:
            assert img.size == (640, 480)

        for _ in range(2):
            path = loop.run(session.capture_still(None), timeout=20)
            try:
                assert "olympus" in path.name
                assert Image.open(path).getexif()[0x0112] == 6  # EXIF orientation
            finally:
                path.unlink()

        # the live view goes on after a photo
        after = loop.run(session.next_frame(None, first.seq, 5.0), timeout=10)
        assert after.seq > first.seq

    assert not fake.streaming


def test_photo_from_standby_does_not_keep_the_live_view(fake: FakeOlympus):
    driver = _driver(fake)

    with running_session(driver) as (session, loop):
        session.AFTER_PHOTO_HOLD = 0.2
        loop.run(session.capture_still(None), timeout=20).unlink()

        assert wait_until(lambda: session.stats().mode == "standby")
        assert not fake.streaming
        # the shutter fired while the live view was running
        assert fake.commands.index("exec_takemisc startliveview") < fake.commands.index("exec_shutter 1st2ndpush")


def test_standby_stops_the_live_view(fake: FakeOlympus):
    driver = _driver(fake)

    with running_session(driver) as (session, loop):
        loop.run(session.next_frame(None, None, 5.0), timeout=10)
        session.request_mode(Mode.STANDBY)

        assert wait_until(lambda: not fake.streaming)


def test_busy_camera_is_asked_again_for_the_live_view(fake: FakeOlympus):
    fake.refuse["exec_takemisc startliveview"] = 3
    driver = _driver(fake)

    driver.open()
    try:
        driver.set_mode(Mode.PREVIEW)

        assert fake.streaming
        assert driver.read_preview(2.0)
    finally:
        driver.close()

    assert not fake.streaming


def test_live_view_refused_for_good_is_an_error(fake: FakeOlympus):
    fake.refuse["exec_takemisc startliveview"] = 100
    driver = _driver(fake)

    driver.open()
    try:
        with pytest.raises(Exception, match="Error #500"):
            driver.set_mode(Mode.PREVIEW)
    finally:
        driver.close()


def test_stalled_live_view_is_requested_again(fake: FakeOlympus):
    driver = _driver(fake)
    driver.LIVEVIEW_STALL_TIMEOUT = 0.1

    driver.open()
    try:
        fake.send_frames = False
        driver.set_mode(Mode.PREVIEW)
        assert driver.read_preview(0.2) is None
        assert fake.commands.count("exec_takemisc startliveview") == 2

        fake.send_frames = True
        assert driver.read_preview(2.0)
    finally:
        driver.close()


def test_packets_of_somebody_else_are_ignored(fake: FakeOlympus):
    driver = _driver(fake)
    fake.send_frames = False

    driver.open()
    try:
        driver.set_mode(Mode.PREVIEW)
        assert driver._socket
        address = ("127.0.0.1", driver._socket.getsockname()[1])
        for packet in (b"", b"hello", b"\x00" * 100):
            driver._socket.sendto(packet, address)

        assert driver.read_preview(0.2) is None
    finally:
        driver.close()


def test_missing_image_fails_the_photo_but_keeps_the_camera(fake: FakeOlympus):
    fake.takes_photos = False
    driver = _driver(fake, capture_timeout=0.5)

    with running_session(driver) as (session, loop):
        with pytest.raises(CaptureFailed, match="no new image"):
            loop.run(session.capture_still(None), timeout=20)

        fake.takes_photos = True
        loop.run(session.capture_still(None), timeout=20).unlink()

    assert fake.commands.count("get_commandlist") == 1


@pytest.mark.parametrize("failure", ["shutter", "download"])
def test_failed_commands_reconnect_the_camera(failure: str, fake: FakeOlympus):
    if failure == "shutter":
        fake.refuse["exec_shutter 1st2ndpush"] = 1
    else:
        fake.download_status = 404
    driver = _driver(fake)

    with running_session(driver) as (session, loop):
        with pytest.raises(RuntimeError, match="capture failed"):
            loop.run(session.capture_still(None), timeout=20)

        assert wait_until(lambda: fake.commands.count("get_commandlist") == 2)
        fake.download_status = 200
        loop.run(session.capture_still(None), timeout=20).unlink()


def test_spaces_around_the_address_are_ignored(fake: FakeOlympus):
    camera = olympus.Camera(f" {fake.address} ")

    assert camera.URL_PREFIX == f"http://{fake.address}/"
    assert camera.HEADERS["Host"] == fake.address


def test_unreachable_camera():
    driver = OlympusDriver(GroupCameraOlympus(device_ip="127.0.0.1:1"))

    with pytest.raises(requests.ConnectionError):
        driver.open()
    driver.close()
    driver.close()  # closing twice is fine


def test_waiting_times_cover_the_download():
    driver = OlympusDriver(GroupCameraOlympus(capture_timeout=50.0, download_timeout=40.0))

    assert driver.capture_timeout == driver.call_timeout == 120.0


def test_slow_download_is_aborted(fake: FakeOlympus):
    driver = _driver(fake)
    driver.open()
    try:
        assert driver._camera
        with pytest.raises(TimeoutError, match="did not finish"):
            driver._camera.download_image("/DCIM/P0000001.JPG", timeout=-1)  # 0 is not over while a coarse clock stands still
    finally:
        driver.close()


@pytest.mark.parametrize(
    ("resolutions", "expected"),
    [(["0320x0240", "1280x0960", "0640x0480"], "1280x0960"), ([], "0640x0480"), (None, "0640x0480")],
)
def test_best_liveview_resolution(resolutions: list[str] | None, expected: str):
    camera = MagicMock()
    camera.get_commands.return_value = {"switch_cammode": SimpleNamespace(args={"mode": {"rec": {"lvqty": resolutions}}})}

    assert select_liveview_quality(camera) == expected


@pytest.mark.parametrize(
    ("ready_after", "early_poll_duration", "busy", "expected_polls"),
    [
        (0.2, 0.0, False, [0.3]),  # found by the additional early poll
        (0.5, 0.0, False, [0.3, 0.8]),  # the regular polls are not postponed by the early one...
        (2.0, 0.2, False, [0.3, 0.8, 1.6, 2.4]),
        (2.0, 1.0, False, [0.3, 1.3, 2.1]),  # ...unless it takes longer
        (99.0, 0.0, True, [0.3, 0.8, 1.6, 2.4, 3.2, 4.0]),  # early poll is not counted: reset after 5 regular polls
    ],
)
def test_capture_poll_schedule(monkeypatch, ready_after: float, early_poll_duration: float, busy: bool, expected_polls: list[float]):
    clock = 0.0
    polls: list[float] = []
    connects: list[float] = []

    def advance(seconds: float):
        nonlocal clock
        clock += seconds

    def list_images():
        polls.append(round(clock, 3))
        ready = clock >= ready_after
        if len(polls) == 1:
            advance(early_poll_duration)
        if busy:
            raise RuntimeError("camera busy")
        return [SimpleNamespace(file_name="/DCIM/new.jpg", date_time="2026-01-01T00:00:00")] if ready else []

    def connect():
        connects.append(round(clock, 3))
        return driver._camera

    driver = OlympusDriver(GroupCameraOlympus(capture_timeout=4.5 if busy else 15.0))
    monkeypatch.setattr(olympus, "time", SimpleNamespace(monotonic=lambda: clock, sleep=advance))
    monkeypatch.setattr(driver, "_camera", MagicMock(list_images=list_images))
    monkeypatch.setattr(driver, "_connect", connect)

    if busy:
        with pytest.raises(CaptureFailed):
            driver._wait_for_new_image(set())
        assert connects == [4.0]
    else:
        assert driver._wait_for_new_image(set()) == "/DCIM/new.jpg"

    assert polls[: len(expected_polls)] == expected_polls
