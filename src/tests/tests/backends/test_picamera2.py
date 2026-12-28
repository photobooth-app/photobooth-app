"""run on a Raspberry Pi with a camera attached"""

import gc
import io
import logging
import time
from pathlib import Path

import piexif
import pytest
from PIL import Image

from photobooth.utils.helper import is_rpi

if not is_rpi():
    pytest.skip("platform not raspberry pi, test of backends skipped", allow_module_level=True)

from photobooth.appconfig import appconfig
from photobooth.services.backends.picamera2 import Picamera2Driver
from photobooth.services.camera.driver import Mode
from photobooth.services.config.groups.cameras import GroupCameraPicamera2
from photobooth.services.recorder.video import SoftwareVideoRecorder

from ..util import assert_discovery_does_not_disturb, connected_camera, running_session, wait_until

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture(scope="module")
def camera():
    camera_num = int(connected_camera(Picamera2Driver))
    driver = Picamera2Driver(GroupCameraPicamera2(camera_num=camera_num, optimized_lowlight_short_exposure=True, orientation="3: 180°"))

    with running_session(driver) as (session, loop):
        yield driver, session, loop


def _frame(session, loop, after: int | None = None):
    return loop.run(session.next_frame(None, after, 5.0), timeout=10)


def _size_of(path) -> tuple[int, int]:
    with Image.open(path) as img:
        img.load()
        return img.size


def _open_dma_heaps() -> int:
    gc.collect()  # picamera2 objects are part of reference cycles
    return sum(1 for fd in Path("/proc/self/fd").iterdir() if fd.is_symlink() and "/dma_heap/" in str(fd.readlink()))


def test_missing_camera_leaves_no_files_open():
    Picamera2Driver.discover()  # starts libcamera, which keeps one open for itself
    before = _open_dma_heaps()

    for _ in range(5):
        driver = Picamera2Driver(GroupCameraPicamera2(camera_num=99))
        with pytest.raises(Exception):  # noqa: B017
            driver.open()
        driver.close()
    del driver

    assert _open_dma_heaps() <= before


def test_reopening_leaves_no_files_open():
    # before the tests with the fixture, that one keeps the camera
    driver = Picamera2Driver(GroupCameraPicamera2(camera_num=int(connected_camera(Picamera2Driver))))
    before = _open_dma_heaps()

    for _ in range(3):
        driver.open()
        driver.set_mode(Mode.PREVIEW)
        driver.set_mode(Mode.STILL)
        driver.close()

    assert _open_dma_heaps() <= before


def test_discover_while_streaming(camera):
    driver, session, loop = camera

    assert_discovery_does_not_disturb(session, loop, str(driver._config.camera_num))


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

    # Live view continues in the photo configuration until the hold expires.
    _frame(session, loop)
    assert wait_until(lambda: session.stats().mode == "video", timeout=session.AFTER_PHOTO_HOLD + 2)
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
    _frame(session, loop)
    assert driver._running is Mode.STILL
    assert wait_until(lambda: driver._running is Mode.PREVIEW, timeout=session.AFTER_PHOTO_HOLD + 2)


def test_photo_after_countdown_is_exposed_after_the_trigger(camera, monkeypatch: pytest.MonkeyPatch):
    driver, session, loop = camera
    capture_still = driver.capture_still
    exposure_starts: list[int] = []  # ns after the trigger

    def capture(view: int):
        triggered = time.monotonic_ns()
        picture = capture_still(view)
        exposure_starts.append(picture._metadata["SensorTimestamp"] - 1000 * picture._metadata["ExposureTime"] - triggered)
        return picture

    monkeypatch.setattr(driver, "capture_still", capture)

    for _ in range(3):
        _frame(session, loop)
        session.prepare_still()
        assert wait_until(lambda: driver._running is Mode.STILL)
        _frame(session, loop, after=_frame(session, loop).seq)  # frames are on their way

        loop.run(session.capture_still(None), timeout=15).unlink()

    assert len(exposure_starts) == 3
    assert min(exposure_starts) >= 0


def test_autofocus_stays_continuous_after_switching(camera):
    driver, session, loop = camera
    if "AfMode" not in driver._camera.camera_controls:
        pytest.skip("camera has no autofocus")

    loop.run(session.capture_still(None), timeout=15).unlink()
    assert wait_until(lambda: driver._running is Mode.PREVIEW, timeout=session.AFTER_PHOTO_HOLD + 2)
    _frame(session, loop, after=_frame(session, loop).seq)
    time.sleep(1.5)

    if "AfState" not in driver._metadata:
        pytest.skip("the tuning file of the camera has no autofocus algorithm")

    # 0 is idle: autofocus is switched off
    assert driver._metadata["AfState"] != 0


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


def test_many_mode_switches(camera, monkeypatch: pytest.MonkeyPatch):
    """switching needs big buffers, running out of memory shows up after a while"""
    driver, session, loop = camera
    monkeypatch.setattr(session, "AFTER_PHOTO_HOLD", 0)  # exercise both configurations on every iteration

    for _ in range(15):
        loop.run(session.capture_still(None), timeout=15).unlink()
        _frame(session, loop)
        assert driver._running is Mode.PREVIEW

    assert session.stats().state == "running"
    assert session.stats().last_error is None


def test_video(camera):
    _, session, loop = camera

    recorder = SoftwareVideoRecorder(lambda after: loop.run(session.next_source(after, 5.0)), "Picamera2Driver")
    recording = loop.run(session.reserve_recording())
    try:
        path = recorder.start_recording(video_framerate=5, recording=recording)
        time.sleep(2)
        recorder.stop_recording()
    finally:
        recording.clear()

    assert path and path.is_file() and path.stat().st_size > 0


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, (1152, 648)),
        ({"preview_resolution_reduce_factor": 4}, (576, 324)),
        ({"preview_resolution_reduce_factor": 1}, (1920, 1080)),
        ({"video_resolution_width": 0, "video_resolution_height": 0, "cam_resolution_width": 3280, "cam_resolution_height": 2464}, (1640, 1232)),
    ],
)
def test_live_view_size_follows_the_factor(config: dict, expected: tuple[int, int]):
    driver = Picamera2Driver(GroupCameraPicamera2(**config))

    assert driver._streams(driver._modes.video)["lores"]["size"] == expected
