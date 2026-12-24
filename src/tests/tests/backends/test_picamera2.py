"""run on a Raspberry Pi with a camera attached"""

import io
import logging
import time
from unittest.mock import MagicMock

import piexif
import pytest
from PIL import Image

from photobooth.utils.helper import is_rpi

if not is_rpi():
    pytest.skip("platform not raspberry pi, test of backends skipped", allow_module_level=True)

from photobooth.appconfig import appconfig
from photobooth.services.backends.encoder.video import SoftwareVideoRecorder
from photobooth.services.backends.picamera2 import Picamera2Driver
from photobooth.services.camera.driver import Mode
from photobooth.services.config.groups.cameras import GroupCameraPicamera2

from ..util import running_session, wait_until

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture(scope="module")
def camera():
    driver = Picamera2Driver(GroupCameraPicamera2(optimized_lowlight_short_exposure=True, orientation="3: 180°"))

    with running_session(driver) as (session, loop):
        yield driver, session, loop


def _frame(session, loop, after: int | None = None):
    return loop.run(session.next_frame(None, after, 5.0), timeout=10)


def _size_of(path) -> tuple[int, int]:
    with Image.open(path) as img:
        img.load()
        return img.size


def test_live_view(camera):
    _, session, loop = camera

    frame = _frame(session, loop)
    for _ in range(10):
        frame = _frame(session, loop, after=frame.seq)

    with Image.open(io.BytesIO(frame.data)) as img:
        assert img.size == (1152, 648)
    assert wait_until(lambda: session.stats().exposure_time_ms is not None)


def test_photo_without_countdown(camera):
    _, session, loop = camera

    path = loop.run(session.capture_still(None), timeout=15)
    try:
        assert "picamera2" in path.name
        width, height = _size_of(path)
        assert width >= 3840 and height >= 2160

        exif = piexif.load(str(path))
        assert exif["0th"][piexif.ImageIFD.Orientation] == 1  # flipped by the camera already
        assert piexif.ExifIFD.ExposureTime in exif["Exif"]
    finally:
        path.unlink()

    # back to the live view
    assert wait_until(lambda: session.stats().mode == "video")
    _frame(session, loop, after=_frame(session, loop).seq)


def test_countdown_switches_to_the_photo_configuration(camera):
    driver, session, loop = camera

    _frame(session, loop)
    session.prepare_still()
    assert wait_until(lambda: driver._running is Mode.STILL)

    # the live view goes on during the countdown
    frame = _frame(session, loop)
    _frame(session, loop, after=frame.seq)

    loop.run(session.capture_still(None), timeout=15).unlink()
    assert wait_until(lambda: driver._running is Mode.PREVIEW)


def test_autofocus_stays_continuous_after_switching(camera):
    driver, session, loop = camera
    if "AfMode" not in driver._camera.camera_controls:
        pytest.skip("camera has no autofocus")

    loop.run(session.capture_still(None), timeout=15).unlink()
    _frame(session, loop, after=_frame(session, loop).seq)
    time.sleep(1.5)

    if "AfState" not in driver._metadata:
        pytest.skip("the tuning file of the camera has no autofocus algorithm")

    # 0 is idle: autofocus is switched off
    assert driver._metadata["AfState"] != 0


@pytest.mark.parametrize(
    ("states", "started_ago", "expected_frames"),
    [
        ([0, 1, 1, 2, 2], 1.0, 4),  # idle, scanning, focused
        ([1, 3, 3], 1.0, 2),  # no focus found, waiting longer does not help
        ([None, None], 0.0, 1),  # the tuning file of the camera has no autofocus algorithm
        ([1], 10.0, 0),  # there was enough time already, e.g. during the countdown
    ],
)
def test_photo_after_a_start_waits_for_the_autofocus(states: list[int | None], started_ago: float, expected_frames: int):
    driver = Picamera2Driver(GroupCameraPicamera2())
    driver._camera = MagicMock(camera_controls={"AfMode": (0, 2, 0)})
    driver._camera.capture_metadata.side_effect = [{} if state is None else {"AfState": state} for state in states]
    driver._started_at = time.monotonic() - started_ago

    driver._wait_for_focus()

    assert driver._camera.capture_metadata.call_count == expected_frames


def test_waiting_for_the_autofocus_is_limited():
    driver = Picamera2Driver(GroupCameraPicamera2())
    driver.FOCUS_WAIT = 0.1
    driver._camera = MagicMock(camera_controls={"AfMode": (0, 2, 0)})
    driver._camera.capture_metadata.return_value = {"AfState": 1}
    driver._started_at = start = time.monotonic()

    driver._wait_for_focus()

    assert 0.1 <= time.monotonic() - start < 1


def test_standby_stops_the_camera_and_wakes_up(camera):
    driver, session, loop = camera

    for _ in range(3):
        session.request_mode(Mode.STANDBY)
        assert wait_until(lambda: session.stats().mode == "standby")
        assert not driver._camera.started

        _frame(session, loop)
        assert driver._camera.started

    loop.run(session.capture_still(None), timeout=15).unlink()


def test_photo_from_standby(camera):
    _, session, loop = camera

    session.request_mode(Mode.STANDBY)
    assert wait_until(lambda: session.stats().mode == "standby")

    loop.run(session.capture_still(None), timeout=15).unlink()


def test_many_mode_switches(camera):
    """switching needs big buffers, running out of memory shows up after a while"""
    _, session, loop = camera

    for _ in range(15):
        loop.run(session.capture_still(None), timeout=15).unlink()
        _frame(session, loop)

    assert session.stats().state == "running"
    assert session.stats().last_error is None


def test_video(camera):
    _, session, loop = camera

    recorder = SoftwareVideoRecorder(lambda after: _frame(session, loop, after), "Picamera2Driver")
    path = recorder.start_recording(video_framerate=5)
    time.sleep(2)
    recorder.stop_recording()

    assert path and path.is_file() and path.stat().st_size > 0
