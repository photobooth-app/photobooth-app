"""CameraSession holds everything all cameras have in common, so it is tested once here with a fake driver."""

import asyncio
import errno
import io
import threading
import time
from collections.abc import Callable
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from unittest.mock import patch

import av
import piexif
import pytest
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.services import acquisition
from photobooth.services.acquisition import AcquisitionService
from photobooth.services.backends.virtualcamera import VirtualCameraDriver
from photobooth.services.camera.driver import CameraDriver, JpegPicture, Mode, Picture
from photobooth.services.camera.session import CameraSession, State
from photobooth.services.config.groups.cameras import GroupCameraVirtual
from photobooth.utils.exceptions import BackendNotRunning, CameraBusy, CameraConfigError, CameraUnavailable, CaptureFailed, RecordingFailed

from ..util import running_session, wait_until


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 16), (10, 20, 30)).save(buffer, format="JPEG")
    return buffer.getvalue()


JPEG = _jpeg()


class FakeDriver(CameraDriver):
    file_prefix = "fake"
    capture_timeout = 3.0

    def __init__(self, idle_timeout: float | None = None):
        super().__init__(orientation="6: 90°", idle_timeout=idle_timeout)
        self.calls: list[str] = []
        self.reads = 0

        # behaviour, to be changed by the tests
        self.open_errors: list[Exception] = []
        self.capture_errors: list[Exception] = []
        self.preview_errors: list[Exception] = []
        self.picture: Callable[[], Picture | None] = lambda: JpegPicture(JPEG)
        self.block_read = threading.Event()  # read_preview hangs while set
        self.unblock_read = threading.Event()
        self.block_capture = threading.Event()  # capture_still waits for the release
        self.release_capture = threading.Event()

    def open(self):
        self.calls.append("open")
        if self.open_errors:
            raise self.open_errors.pop(0)

    def close(self):
        self.calls.append("close")

    def set_mode(self, mode: Mode):
        self.calls.append(mode.name)

    def read_preview(self, timeout: float) -> Picture | None:
        if self.block_read.is_set():
            self.unblock_read.wait(10)

        time.sleep(0.01)
        if self.preview_errors:
            raise self.preview_errors.pop(0)

        self.reads += 1
        return self.picture()

    def capture_still(self, view: int) -> Picture:
        self.calls.append("capture")
        if self.block_capture.is_set():
            self.release_capture.wait(5)
        if self.capture_errors:
            raise self.capture_errors.pop(0)

        return JpegPicture(JPEG, view=view)


def _capture(session: CameraSession, loop):
    path = loop.run(session.capture_still(None), timeout=10)
    data = path.read_bytes()
    path.unlink()
    return data


def _frame(session: CameraSession, loop, after=None, timeout=3.0):
    return loop.run(session.next_frame(None, after, timeout), timeout=timeout + 2)


def test_still_and_preview_have_the_orientation_applied():
    with running_session(FakeDriver()) as (session, loop):
        for data in (_capture(session, loop), _frame(session, loop).data):
            assert piexif.load(data)["0th"][piexif.ImageIFD.Orientation] == 6


def test_still_is_written_once_with_orientation_and_camera_metadata(tmp_path: Path):
    exif = piexif.dump({"0th": {piexif.ImageIFD.Orientation: 1}, "Exif": {piexif.ExifIFD.ExposureTime: (1, 125)}})
    original = io.BytesIO()
    piexif.insert(exif, JPEG, original)
    driver = FakeDriver()
    driver.capture_still = lambda view: JpegPicture(original.getvalue(), view=view)

    with running_session(driver) as (session, loop):
        file = NamedTemporaryFile(dir=tmp_path, delete=False)
        with (
            patch("photobooth.services.camera.encoder.NamedTemporaryFile", return_value=file),
            patch.object(file, "write", wraps=file.write) as write,
        ):
            data = _capture(session, loop)

    write.assert_called_once_with(data)
    metadata = piexif.load(data)
    assert metadata["0th"][piexif.ImageIFD.Orientation] == 6
    assert metadata["Exif"][piexif.ExifIFD.ExposureTime] == (1, 125)
    assert data[data.index(b"\xff\xda") :] == JPEG[JPEG.index(b"\xff\xda") :]


def test_frames_are_not_queued():
    with running_session(FakeDriver()) as (session, loop):
        first = _frame(session, loop)
        # Let another consumer see a later frame before the slow consumer asks again.
        later = _frame(session, loop, after=first.seq + 5)
        newest = _frame(session, loop, after=first.seq)

        assert newest.seq >= later.seq
        assert newest.timestamp > first.timestamp


def test_camera_stays_in_standby_without_demand():
    driver = FakeDriver()
    with running_session(driver) as (session, loop):
        assert wait_until(lambda: "STANDBY" in driver.calls)
        time.sleep(0.05)
        assert driver.reads == 0

        _frame(session, loop)
        assert driver.reads > 0
        assert session.stats().mode == "video"


def test_camera_returns_to_standby_when_idle():
    driver = FakeDriver(idle_timeout=0.2)
    with running_session(driver) as (session, loop):
        _frame(session, loop)

        assert wait_until(lambda: session.stats().mode == "standby", timeout=3)
        reads = driver.reads
        time.sleep(0.1)
        assert driver.reads == reads

        _frame(session, loop)


def test_request_mode_standby_and_video():
    driver = FakeDriver()
    with running_session(driver) as (session, loop):
        session.request_mode(Mode.PREVIEW)
        assert wait_until(lambda: session.stats().mode == "video")

        session.request_mode(Mode.STANDBY)
        assert wait_until(lambda: session.stats().mode == "standby")


@pytest.mark.parametrize("error", [RuntimeError("camera unplugged"), OSError(19, "No such device"), ValueError("broken")])
def test_reconnects_after_error(error: Exception):
    driver = FakeDriver()
    driver.preview_errors = [error]
    with running_session(driver) as (session, loop):
        _frame(session, loop)

        assert [call for call in driver.calls if call in ("open", "close")][:3] == ["open", "close", "open"]
        assert session.stats().last_error


def test_reconnected_camera_is_configured_again():
    driver = FakeDriver()
    with running_session(driver) as (session, loop):
        _frame(session, loop)
        driver.preview_errors = [RuntimeError("camera unplugged")]

        assert wait_until(lambda: driver.calls.count("open") == 2)
        assert wait_until(lambda: "PREVIEW" in driver.calls[driver.calls.index("close") :])


def test_reconnects_until_the_camera_is_back():
    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there")] * 3
    with running_session(driver) as (session, loop):
        _frame(session, loop)
        assert driver.calls.count("open") == 4


def test_backoff_doubles_up_to_the_maximum():
    delays: list[float] = []
    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there")] * 5
    sleep = asyncio.sleep

    async def record(delay, *args, **kwargs):
        delays.append(delay)
        await sleep(0)

    with patch("photobooth.services.camera.session.asyncio.sleep", record), running_session(driver, retry_delay=4) as (session, _):
        assert wait_until(session.is_running)

    assert delays[:5] == [4, 8, 16, 20, 20]


def test_backoff_keeps_growing_if_failing_takes_long():
    """the time it takes to close a lost camera does not count as working connection"""
    clock = [1000.0]
    delays: list[float] = []
    sleep = asyncio.sleep

    class SlowlyFailing(FakeDriver):
        def close(self):
            clock[0] += 60  # longer than a connection needs to be considered stable
            super().close()

    async def record(delay, *args, **kwargs):
        delays.append(delay)
        await sleep(0)

    driver = SlowlyFailing()
    driver.preview_errors = [RuntimeError("cable pulled")] * 5
    with patch("photobooth.utils.backoff.time", SimpleNamespace(monotonic=lambda: clock[0])):
        with patch("photobooth.services.camera.session.asyncio.sleep", record), running_session(driver, retry_delay=4) as (session, _):
            session.request_mode(Mode.PREVIEW)
            assert wait_until(lambda: len(delays) >= 5)

    assert delays[:5] == [4, 8, 16, 20, 20]


def test_backoff_starts_over_after_a_working_connection():
    delays: list[float] = []
    sleep = asyncio.sleep

    async def record(delay, *args, **kwargs):
        delays.append(delay)
        await sleep(0)

    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there")] * 3
    with patch("photobooth.services.camera.session.asyncio.sleep", record), running_session(driver, retry_delay=4) as (session, loop):
        session.backoff.stable_after = 0.1
        _frame(session, loop)
        time.sleep(0.2)

        driver.preview_errors = [RuntimeError("cable pulled")]
        assert wait_until(lambda: len(delays) == 4)

    assert delays[:4] == [4, 8, 16, 4]


def test_config_error_is_permanent():
    driver = FakeDriver()
    driver.open_errors = [CameraConfigError("resolution not supported")]
    with running_session(driver) as (session, loop):
        assert wait_until(lambda: session.stats().state == "failed")

        with pytest.raises(CameraUnavailable, match="resolution not supported"):
            _capture(session, loop)
        time.sleep(0.05)
        assert driver.calls == ["open", "close"]


def test_failed_capture_keeps_the_camera_connected():
    driver = FakeDriver()
    driver.capture_errors = [CaptureFailed("no autofocus")] * 2
    with running_session(driver) as (session, loop):
        for _ in range(2):
            with pytest.raises(CaptureFailed, match="no autofocus"):
                _capture(session, loop)

        assert _capture(session, loop)
        assert "close" not in driver.calls


def test_other_capture_error_reconnects():
    driver = FakeDriver()
    driver.capture_errors = [RuntimeError("usb gone")]
    with running_session(driver) as (session, loop):
        with pytest.raises(RuntimeError, match="usb gone"):
            _capture(session, loop)

        assert _capture(session, loop)
        assert driver.calls.count("open") == 2


def test_capture_waits_for_a_reconnect():
    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there")]
    with running_session(driver, retry_delay=0.2) as (session, loop):
        assert _capture(session, loop)


def test_capture_given_up_is_not_taken_later():
    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there")]
    driver.capture_timeout = 0.1
    with running_session(driver, retry_delay=0.3) as (session, loop):
        with pytest.raises(CameraUnavailable):
            _capture(session, loop)

        assert wait_until(session.is_running)
        time.sleep(0.1)
        assert "capture" not in driver.calls


@pytest.mark.parametrize("given_up", ["timeout", "cancel"])
def test_capture_given_up_while_switching_is_not_taken(given_up: str):
    """switching to the photo resolution may take long, nobody shall be flashed after the app reported an error"""
    driver = FakeDriver()
    switching, switched = threading.Event(), threading.Event()
    set_mode = driver.set_mode

    def slow_set_mode(mode: Mode):
        if mode is Mode.STILL:
            switching.set()
            switched.wait(5)
        set_mode(mode)

    driver.set_mode = slow_set_mode
    if given_up == "timeout":
        driver.capture_timeout = 0.1

    with running_session(driver) as (session, loop):
        future = loop.submit(session.capture_still(None))
        assert switching.wait(5)
        if given_up == "cancel":
            future.cancel()
            time.sleep(0.05)
        else:
            with pytest.raises(TimeoutError):
                future.result(timeout=5)

        switched.set()
        _frame(session, loop)  # the session goes on
        assert "capture" not in driver.calls


def test_second_capture_is_rejected():
    driver = FakeDriver()
    driver.block_capture.set()
    with running_session(driver) as (session, loop):
        first = loop.submit(session.capture_still(None))
        assert wait_until(lambda: "capture" in driver.calls)

        with pytest.raises(CameraBusy):
            loop.run(session.capture_still(None), timeout=5)

        driver.release_capture.set()
        first.result(timeout=5).unlink()


def test_cancelled_capture_leaves_no_file():
    driver = FakeDriver()
    driver.block_capture.set()
    with running_session(driver) as (session, loop):
        future = loop.submit(session.capture_still(None))
        assert wait_until(lambda: "capture" in driver.calls)
        future.cancel()

        with patch.object(session._still_encoder, "save") as save:
            driver.release_capture.set()
            _frame(session, loop)
            save.assert_not_called()


def test_countdown_keeps_the_preview_mode_without_still_mode_support():
    driver = FakeDriver()
    with running_session(driver) as (session, loop):
        first = _frame(session, loop)
        session.prepare_still()
        assert wait_until(lambda: session._wanted_until > 0)

        _frame(session, loop, after=first.seq)
        assert "STILL" not in driver.calls  # the live view goes on as it is, until the photo is taken

        _capture(session, loop)
        assert driver.calls[driver.calls.index("capture") - 1] == "STILL"


def test_prepare_still_right_after_start_is_not_lost():
    driver = FakeDriver()
    set_mode = driver.set_mode

    def slow_set_mode(mode: Mode):
        time.sleep(0.2)
        set_mode(mode)

    driver.set_mode = slow_set_mode
    with running_session(driver) as (session, _):
        time.sleep(0.05)  # switching to standby now
        session.prepare_still()

        assert wait_until(lambda: session._wanted_until > 0)


def test_stalled_preview_reconnects():
    driver = FakeDriver()
    driver.stall_timeout = 0.1
    driver.picture = lambda: None
    with running_session(driver) as (session, _):
        session.request_mode(Mode.PREVIEW)
        assert wait_until(lambda: driver.calls.count("open") == 2)


def test_other_views_do_not_hide_a_stalled_live_view():
    """with a camera per view, the others may go on while the one for the live view is gone"""
    driver = FakeDriver()
    driver.num_views = 2
    driver.stall_timeout = 0.1
    driver.picture = lambda: JpegPicture(JPEG, view=1)
    with running_session(driver) as (session, loop):
        session.request_mode(Mode.PREVIEW)

        assert wait_until(lambda: driver.calls.count("open") >= 2)
        assert session.stats().preview_fps == 0


@pytest.mark.parametrize(("idle_timeout", "mode"), [(10, "standby"), (None, "still")])
def test_photos_can_be_taken_without_streaming(idle_timeout: float | None, mode: str):
    """a camera used for photos only must not start its live view for them, and goes to standby only if enabled"""
    driver = FakeDriver(idle_timeout)
    driver.stream_for_stills = False
    with running_session(driver) as (session, loop):
        session.AFTER_PHOTO_HOLD = 0.2
        session.prepare_still()
        for _ in range(2):
            _capture(session, loop)
            assert wait_until(lambda: session.stats().mode == mode)

        time.sleep(0.05)
        assert session.stats().mode == mode
        assert driver.calls[-1] == ("STANDBY" if idle_timeout else "capture")
        assert driver.reads == 0

        session.request_mode(Mode.STANDBY)  # always possible if asked for
        assert wait_until(lambda: session.stats().mode == "standby")


def test_camera_stays_ready_for_the_next_photo_of_a_series():
    driver = FakeDriver(idle_timeout=10)
    driver.stream_for_stills = False
    with running_session(driver) as (session, loop):
        session.AFTER_PHOTO_HOLD = 0.5
        session.prepare_still()
        _capture(session, loop)
        time.sleep(0.05)  # the next countdown starts a moment later
        session.prepare_still()
        _capture(session, loop)

        assert "STANDBY" not in driver.calls[driver.calls.index("capture") :]
        assert wait_until(lambda: session.stats().mode == "standby")  # no further photo


@pytest.mark.parametrize("idle_timeout", [30, None])
def test_preview_stays_in_still_mode_between_photos(idle_timeout: float | None):
    driver = FakeDriver(idle_timeout)
    driver.can_preview_in_still_mode = True
    now = 1000.0
    with patch("photobooth.services.camera.session.time", SimpleNamespace(monotonic=lambda: now)), running_session(driver) as (session, loop):
        _frame(session, loop)
        session.prepare_still()
        assert wait_until(lambda: session.stats().mode == "still")
        _capture(session, loop)
        _frame(session, loop)
        assert session.is_available()

        # The next countdown starts inside the hold but lasts longer than it.
        now += 1
        session.prepare_still()
        assert wait_until(lambda: session._wanted_until == now + session.PREPARE_HOLD)
        now += session.AFTER_PHOTO_HOLD
        _frame(session, loop)
        _capture(session, loop)
        _frame(session, loop)
        assert driver.calls[driver.calls.index("STILL") :] == ["STILL", "capture", "capture"]

        now += session.AFTER_PHOTO_HOLD + 0.1
        assert wait_until(lambda: session.stats().mode == "video")
        _frame(session, loop)


def test_countdown_can_start_in_still_mode_from_standby():
    driver = FakeDriver()
    driver.can_preview_in_still_mode = True
    with running_session(driver) as (session, loop):
        assert wait_until(lambda: session.stats().mode == "standby")
        session.prepare_still()
        _frame(session, loop)
        assert driver.calls[-2:] == ["STANDBY", "STILL"]

        session.request_mode(Mode.STANDBY)
        assert wait_until(lambda: session.stats().mode == "standby")
        _frame(session, loop)
        assert session.stats().mode == "video"


def test_preview_leaves_still_mode_if_no_photo_follows():
    driver = FakeDriver()
    driver.can_preview_in_still_mode = True
    with running_session(driver) as (session, loop):
        session.PREPARE_HOLD = 0.2
        session.prepare_still()
        assert wait_until(lambda: "STILL" in driver.calls)
        assert wait_until(lambda: session.stats().mode == "video")
        _frame(session, loop)


def test_preview_switches_back_immediately_without_still_mode_support():
    driver = FakeDriver()
    with running_session(driver) as (session, loop):
        _capture(session, loop)
        _frame(session, loop)
        assert driver.calls[-2:] == ["capture", "PREVIEW"]


def test_countdown_prepares_a_camera_without_streaming():
    driver = FakeDriver(idle_timeout=10)
    driver.stream_for_stills = False
    with running_session(driver) as (session, _):
        session.PREPARE_HOLD = 0.2
        assert wait_until(lambda: session.stats().mode == "standby")
        session.prepare_still()

        assert wait_until(lambda: session.stats().mode == "still")
        # no photo follows
        assert wait_until(lambda: session.stats().mode == "standby")
        assert "PREVIEW" not in driver.calls


def test_camera_ready_for_photos_is_configured_again_after_a_reconnect():
    driver = FakeDriver()
    driver.stream_for_stills = False
    with running_session(driver) as (session, loop):
        _capture(session, loop)
        assert wait_until(lambda: session.stats().mode == "still")
        session.reconnect()

        assert wait_until(lambda: driver.calls[-3:] == ["close", "open", "STILL"])
        assert wait_until(lambda: session._interrupted_since is None)  # the next interruption has its full grace period


def test_live_view_goes_on_after_a_photo_without_streaming_for_stills():
    driver = FakeDriver()
    driver.stream_for_stills = False
    with running_session(driver) as (session, loop):
        first = _frame(session, loop)
        _capture(session, loop)

        assert _frame(session, loop, after=first.seq).seq > first.seq
        assert "STANDBY" not in driver.calls[driver.calls.index("capture") :]


def test_picture_that_cannot_be_converted_reconnects():
    class Broken(Picture):
        def to_jpeg(self) -> bytes:
            raise ValueError("damaged")

    driver = FakeDriver()
    driver.picture = Broken
    with running_session(driver) as (session, loop):
        with pytest.raises(TimeoutError):
            _frame(session, loop, timeout=0.5)
        assert wait_until(lambda: driver.calls.count("open") >= 2)
        assert "damaged" in str(session.stats().last_error)


def test_single_broken_picture_is_skipped():
    driver = FakeDriver()
    failed = threading.Event()

    class Broken(Picture):
        def to_jpeg(self) -> bytes:
            failed.set()
            raise ValueError("damaged")

    driver.picture = lambda: JpegPicture(JPEG) if failed.is_set() else Broken()
    with running_session(driver) as (session, loop):
        _frame(session, loop)
        assert failed.is_set()
        assert driver.calls.count("open") == 1


def test_camera_with_only_broken_pictures_is_given_up():
    """the live view must report an error after a while, not show the last frame forever"""

    class Broken(Picture):
        def to_jpeg(self) -> bytes:
            raise ValueError("damaged")

    driver = FakeDriver()
    with running_session(driver, retry_delay=0.1) as (session, loop):
        session.backoff.maximum = 0.1
        session.INTERRUPTION_GRACE = 0.3
        _frame(session, loop)
        driver.picture = Broken
        waiting = loop.submit(session.next_frame(None, None, 3))
        try:
            assert wait_until(lambda: session.stats().state == "reconnecting" and not session.is_available(), timeout=2)
        finally:
            waiting.cancel()


def test_abandoned_capture_does_not_hide_an_outage():
    driver = FakeDriver()
    driver.capture_timeout = 0.1
    driver.open_errors = [RuntimeError("not there")] * 100
    with running_session(driver, retry_delay=10) as (session, loop):
        session.INTERRUPTION_GRACE = 0.2
        with pytest.raises(CameraUnavailable):
            _capture(session, loop)
        time.sleep(0.2)

        assert not session.is_available()


@pytest.mark.parametrize("can_preview_in_still_mode", [False, True])
def test_pause_of_the_live_view_is_no_failure(can_preview_in_still_mode: bool):
    """a camera may deliver nothing for a while, during a countdown or after a photo, without being defective"""
    driver = FakeDriver()
    driver.can_preview_in_still_mode = can_preview_in_still_mode
    with running_session(driver) as (session, loop):
        _frame(session, loop)
        driver.picture = lambda: None
        session.prepare_still()
        assert session.is_available()
        _capture(session, loop)
        with pytest.raises(TimeoutError):
            _frame(session, loop, timeout=0.3)

        assert session.is_available()
        assert driver.calls.count("open") == 1


def test_silent_camera_is_given_up_until_it_delivers_again():
    driver = FakeDriver()
    driver.stall_timeout = 0.1
    with running_session(driver, retry_delay=0.05) as (session, loop):
        session.backoff.maximum = 0.05
        session.INTERRUPTION_GRACE = 0.3
        _frame(session, loop)
        driver.picture = lambda: None

        waiting = loop.submit(session.next_frame(None, None, 0.01))  # keeps the camera awake
        assert wait_until(lambda: session.stats().state == "reconnecting")
        assert session.is_available()  # connecting again takes a while
        waiting.cancel()

        def given_up() -> bool:
            session._loop.call_soon(session._demand)
            return not session.is_available()

        assert wait_until(given_up, timeout=3)

        driver.picture = lambda: JpegPicture(JPEG)
        assert wait_until(lambda: session.stats().state == "running")
        _frame(session, loop)
        assert session.is_available()


def test_camera_hanging_in_a_capture_is_not_available():
    driver = FakeDriver()
    driver.call_timeout = 0.2
    driver.block_capture.set()
    with running_session(driver) as (session, loop):
        with pytest.raises(CameraUnavailable, match="does not respond"):
            _capture(session, loop)

        assert not session.is_available()
        driver.release_capture.set()


def test_failed_camera_is_not_available():
    driver = FakeDriver()
    driver.capture_errors = [CameraConfigError("unsupported format")]
    with running_session(driver) as (session, loop):
        with pytest.raises(RuntimeError):
            _capture(session, loop)

        assert wait_until(lambda: session.stats().state == "failed")
        assert not session.is_available()


class SlowOpen(FakeDriver):
    """connecting takes longer than a call should"""

    call_timeout = 0.2

    def __init__(self):
        super().__init__()
        self.release_open = threading.Event()

    def open(self):
        self.release_open.wait(5)
        super().open()


def test_camera_slow_to_connect_is_used():
    driver = SlowOpen()
    with running_session(driver) as (session, loop):
        assert wait_until(lambda: session.stats().state == State.HUNG.value)
        driver.release_open.set()

        _frame(session, loop)
        assert _capture(session, loop)
        assert driver.calls.count("open") == 1
        assert "close" not in driver.calls


def test_camera_failing_late_to_connect_is_connected_again():
    driver = SlowOpen()
    driver.open_errors = [RuntimeError("no such device")]
    with running_session(driver) as (session, loop):
        assert wait_until(lambda: session.stats().state == State.HUNG.value)
        driver.release_open.set()

        _frame(session, loop)
        assert driver.calls.count("open") == 2
        assert "no such device" in str(session.stats().last_error)


def test_hanging_close_keeps_the_state():
    release = threading.Event()

    class SlowClose(FakeDriver):
        def close(self):
            release.wait(5)
            super().close()

    driver = SlowClose()
    driver.call_timeout = 0.2
    driver.open_errors = [CameraConfigError("resolution not supported")]
    with running_session(driver) as (session, _):
        assert wait_until(lambda: session.stats().state == State.HUNG.value)
        release.set()

        assert wait_until(lambda: session.stats().state == State.FAILED.value, timeout=1)


def test_frame_numbers_continue_after_a_restart(_service_with_fake):
    """a client of the live view keeps asking for frames newer than its last one while the services reload"""
    service, _ = _service_with_fake
    first = service.next_frame_blocking()

    service.stop()
    service.start()

    assert service.next_frame_blocking().seq > first.seq


def test_slow_conversion_does_not_slow_down_reading():
    class Slow(Picture):
        def to_jpeg(self) -> bytes:
            time.sleep(0.2)
            return JPEG

    driver = FakeDriver()
    driver.picture = Slow
    with running_session(driver) as (session, loop):
        _frame(session, loop)
        reads = driver.reads
        time.sleep(0.5)

        # a reader waiting for the conversion would manage 3. Up to 50 are possible, far less on the slow macOS runners.
        assert driver.reads - reads > 10


def test_hanging_driver_is_reported_and_does_not_block_stop():
    driver = FakeDriver()
    driver.call_timeout = 0.2
    with running_session(driver) as (session, loop):
        session.STOP_TIMEOUT = 0.2
        _frame(session, loop)
        driver.block_read.set()
        assert wait_until(lambda: session.stats().state == State.HUNG.value)

        start = time.monotonic()
        with pytest.raises(CameraUnavailable, match="does not respond"):
            loop.run(session.capture_still(None), timeout=5)
        session.stop()
        assert time.monotonic() - start < 2

    driver.unblock_read.set()


def test_hanging_driver_recovers_once_the_call_returns():
    driver = FakeDriver()
    driver.call_timeout = 0.2
    with running_session(driver) as (session, loop):
        _frame(session, loop)
        driver.block_read.set()
        assert wait_until(lambda: session.stats().state == State.HUNG.value)

        driver.block_read.clear()
        driver.unblock_read.set()
        assert wait_until(lambda: driver.calls.count("open") == 2)
        _frame(session, loop)


def test_stop_wakes_everybody_waiting():
    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there")] * 100
    with running_session(driver, retry_delay=10) as (session, loop):
        frame = loop.submit(session.next_frame(None, None, 10))
        still = loop.submit(session.capture_still(None))
        time.sleep(0.05)

        session.stop()

        for future in (frame, still):
            with pytest.raises(BackendNotRunning):
                future.result(timeout=2)


@pytest.fixture
def _service_with_fake(monkeypatch: pytest.MonkeyPatch):
    appconfig.cameras.retry_capture = 3
    driver = FakeDriver()
    service = AcquisitionService()
    monkeypatch.setattr(acquisition, "load_driver", lambda name: lambda config: driver)
    service.start()
    yield service, driver
    service.stop()


def test_recording_without_live_view_never_encodes_jpeg(_service_with_fake):
    service, driver = _service_with_fake
    conversions = []
    preview = threading.Event()

    class RawPicture(Picture):
        def to_jpeg(self) -> bytes:
            preview.set()
            return JPEG

        def to_video_frame(self) -> av.VideoFrame:
            conversions.append(self.timestamp)
            return av.VideoFrame.from_image(Image.new("RGB", (64, 48)))

    driver.picture = RawPicture
    path = service.start_recording(15)
    try:
        assert wait_until(lambda: len(conversions) >= 3)
    finally:
        service.stop_recording()

    assert not preview.is_set()
    with av.open(path) as container:
        # FakeDriver has a 90 degree orientation.
        frame = next(container.decode(video=0))
        assert (frame.width, frame.height) == (48, 64)
    path.unlink()


def test_service_repeats_failed_captures(_service_with_fake):
    service, driver = _service_with_fake
    driver.capture_errors = [CaptureFailed("no autofocus")] * 2

    service.capture_still_blocking().unlink()

    assert driver.calls.count("capture") == 3


def test_service_gives_up_after_the_configured_attempts(_service_with_fake):
    service, driver = _service_with_fake
    driver.capture_errors = [CaptureFailed("no autofocus")] * 5

    with pytest.raises(CaptureFailed):
        service.capture_still_blocking()

    assert driver.calls.count("capture") == 3


def test_service_prepares_the_stills_camera_on_countdown(_service_with_fake):
    service, driver = _service_with_fake
    driver.can_preview_in_still_mode = True  # switches at the start of the countdown

    service.thrill_still()

    assert wait_until(lambda: "STILL" in driver.calls)


@pytest.mark.parametrize("recording", [False, True])
def test_busy_countdowns_leave_lighting_alone_and_allow_later_capture(_service_with_fake, recording):
    service, _ = _service_with_fake

    def countdowns():
        with patch.object(acquisition.pluggy_pm, "hook") as hooks, patch.object(service, "prepare_recording") as audio:
            service.thrill_still()
            service.thrill_multicam()
            service.thrill_video(with_audio=True)
            audio.assert_called_once()
            with pytest.raises(CameraBusy):
                service.capture_still_blocking()
            hooks.acq_thrill.assert_not_called()
            hooks.acq_thrill_still.assert_not_called()
            hooks.acq_thrill_multicam.assert_not_called()
            hooks.acq_thrill_video.assert_not_called()
            hooks.acq_before_shot.assert_not_called()
            hooks.acq_after_shot.assert_not_called()

    if recording:
        path = service.start_recording()
        try:
            countdowns()
        finally:
            service.stop_recording()
            path.unlink(missing_ok=True)
    else:
        with patch.object(acquisition.pluggy_pm.hook, "acq_before_get_still", side_effect=countdowns) as before:
            service.capture_still_blocking().unlink()
            before.assert_called_once()

    # Only the hooks were skipped. The job can take its photo once the camera is free.
    service.capture_still_blocking().unlink()


def test_free_camera_runs_countdown_hooks(_service_with_fake):
    service, _ = _service_with_fake
    with patch.object(acquisition.pluggy_pm, "hook") as hooks:
        service.thrill_still()
        service.thrill_multicam()
        service.thrill_video()
        assert hooks.acq_thrill.call_count == 3
        hooks.acq_thrill_still.assert_called_once()
        hooks.acq_thrill_multicam.assert_called_once()
        hooks.acq_thrill_video.assert_called_once()


def test_service_stop_ends_waiting_calls(_service_with_fake):
    service, driver = _service_with_fake
    driver.picture = lambda: None
    errors: list[Exception] = []

    def wait():
        try:
            service.next_frame_blocking(timeout=10)
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=wait)
    thread.start()
    time.sleep(0.1)
    service.stop()
    thread.join(timeout=3)

    assert not thread.is_alive()
    assert isinstance(errors[0], BackendNotRunning)
    with pytest.raises(BackendNotRunning):
        service.next_frame_blocking()


@pytest.mark.parametrize("error", [OSError(errno.ENOSPC, "No space left on device"), PermissionError(errno.EACCES, "Permission denied")])
def test_write_error_removes_partial_file_without_retry(_service_with_fake, tmp_path: Path, error: OSError):
    service, driver = _service_with_fake
    file = NamedTemporaryFile(dir=tmp_path, delete=False)
    write = file.write

    def fail_write(data: bytes):
        write(data[:10])
        raise error

    with patch("photobooth.services.camera.encoder.NamedTemporaryFile", return_value=file), patch.object(file, "write", fail_write):
        with pytest.raises(RuntimeError, match="cannot save the photo") as failure:
            service.capture_still_blocking()

    assert not isinstance(failure.value, CaptureFailed)
    assert driver.calls.count("capture") == 1
    assert file.closed
    assert not Path(file.name).exists()


@pytest.mark.parametrize("error", [None, OSError("image file is truncated")])
def test_damaged_pictures_are_taken_again_before_creating_a_file(_service_with_fake, error: OSError | None):
    service, driver = _service_with_fake

    class Failing(JpegPicture):
        def to_jpeg(self) -> bytes:
            if error:
                raise error
            return b"damaged"

    def capture_still(view: int) -> Picture:
        driver.calls.append("capture")
        return Failing(JPEG, view=view)

    driver.capture_still = capture_still

    with patch("photobooth.services.camera.encoder.NamedTemporaryFile") as create_file:
        with pytest.raises(CaptureFailed):
            service.capture_still_blocking()

    create_file.assert_not_called()
    assert driver.calls.count("capture") == 3


def test_traceback_of_a_repeated_error_is_logged_once(caplog: pytest.LogCaptureFixture):
    driver = FakeDriver()
    driver.open_errors = [RuntimeError("not there"), RuntimeError("not there"), RuntimeError("not there"), RuntimeError("busy")]

    with running_session(driver) as (session, _):
        assert wait_until(lambda: session.is_running())

    records = [record for record in caplog.records if record.name.endswith("camera.session")]
    tracebacks = [str(record.exc_info[1]) for record in records if record.exc_info and record.exc_info[1]]
    attempts = [record.getMessage() for record in records if "trying again" in record.getMessage()]

    assert tracebacks == ["not there", "busy"]
    assert len(attempts) == 4
    assert all(attempt.endswith(("not there", "busy")) for attempt in attempts)


def test_live_view_is_limited_to_its_framerate_but_not_the_recorder():
    with running_session(VirtualCameraDriver(GroupCameraVirtual()), livestream_framerate=10) as (session, loop):
        _frame(session, loop)

        def rate(next_picture) -> float:
            seq, stamps = None, []
            for _ in range(8):
                picture = loop.run(next_picture(seq), timeout=10)
                seq = picture.seq
                stamps.append(picture.timestamp)
            return 7 / (stamps[-1] - stamps[0])

        assert rate(lambda after: session.next_frame(None, after, 5)) <= 11
        assert rate(lambda after: session.next_source(after, 5)) > 12  # the virtual camera delivers 25, less under load


def test_explicit_video_mode_overrides_photo_countdown():
    driver = FakeDriver()
    driver.can_preview_in_still_mode = True
    driver.default_mode = Mode.STILL
    with running_session(driver) as (session, loop):
        session.prepare_still()
        assert wait_until(lambda: session.stats().mode == "still")
        session.request_mode(Mode.PREVIEW)
        assert wait_until(lambda: session.stats().mode == "video")


def test_recorder_skips_photo_read_already_in_progress():
    driver = FakeDriver()
    driver.can_preview_in_still_mode = True
    driver.default_mode = Mode.STILL
    driver.picture = lambda: JpegPicture(driver.calls[-1].encode())
    driver.block_read.set()
    with running_session(driver) as (session, loop):
        session.prepare_still()
        assert wait_until(lambda: session.stats().mode == "still")
        recording = loop.run(session.reserve_recording())
        first = loop.submit(session.next_source(None, 2))
        loop.call_soon(driver.unblock_read.set)
        frame = first.result(timeout=3)
        recording.clear()
        assert frame.picture.to_jpeg() == b"PREVIEW"
        assert frame.picture.video_requested


def test_recording_protects_session_without_frame_requests():
    driver = FakeDriver(idle_timeout=0.05)
    driver.default_mode = Mode.STILL
    driver.can_preview_in_still_mode = True
    with running_session(driver) as (session, loop):
        recording = loop.run(session.reserve_recording())
        try:
            assert wait_until(lambda: driver.reads >= 10)
            assert session.stats().mode == "video"
            for mode in Mode:
                with pytest.raises(CameraBusy):
                    session.request_mode(mode)
            assert not session.prepare_still()
            assert not session.prepare_video()
            assert session.stats().mode == "video"
            with pytest.raises(CameraBusy):
                loop.run(session.reserve_recording())
            with pytest.raises(CameraBusy):
                loop.run(session.capture_still(None))
            with pytest.raises(CameraBusy):
                loop.run(session.capture_multicam())
        finally:
            recording.clear()
        assert wait_until(lambda: session.stats().mode == "standby")
        next_recording = loop.run(session.reserve_recording())
        recording.clear()  # a timed-out worker finally exits
        assert not session.prepare_still()
        next_recording.clear()
        assert session.prepare_still()
        assert wait_until(lambda: session.stats().mode == "still")


def test_active_photo_prevents_recording():
    driver = FakeDriver()
    driver.block_capture.set()
    with running_session(driver) as (session, loop):
        shot = loop.submit(session.capture_still(None))
        try:
            assert wait_until(lambda: "capture" in driver.calls)
            assert not session.prepare_video()
            assert not session.prepare_still()
            with pytest.raises(CameraBusy):
                loop.run(session.reserve_recording())
        finally:
            driver.release_capture.set()
        shot.result(timeout=5).unlink()
        recording = loop.run(session.reserve_recording())
        recording.clear()


@pytest.mark.parametrize("multicam", [False, True])
@pytest.mark.parametrize("blocking", [False, True])
@pytest.mark.asyncio
async def test_photo_reserves_before_hooks_and_until_cleanup(_service_with_fake, multicam, blocking):
    service, driver = _service_with_fake
    hook = "_before_multicam" if multicam else "_before_still"
    driver.num_views = 2
    driver.capture_multicam = lambda: [driver.capture_still(0), driver.capture_still(1)]

    def try_video():
        with pytest.raises(CameraBusy):
            service.start_recording()

    with (
        patch.object(service, hook, side_effect=try_video) as before,
        patch.object(acquisition.pluggy_pm.hook, "acq_before_get_video") as video,
        patch.object(acquisition.pluggy_pm.hook, "acq_after_shot", side_effect=try_video) as after,
    ):
        if blocking:
            result = service.capture_multicam_blocking() if multicam else service.capture_still_blocking()
        else:
            result = await service.capture_multicam() if multicam else await service.capture_still()
        before.assert_called_once()
        after.assert_called_once()
        video.assert_not_called()
        for path in result if isinstance(result, list) else [result]:
            path.unlink()

    assert driver.calls.count("capture") == (2 if multicam else 1)


def test_video_reserves_before_hooks(_service_with_fake):
    service, driver = _service_with_fake

    def try_photo():
        with pytest.raises(CameraBusy):
            service.capture_still_blocking()
        with pytest.raises(CameraBusy):
            service.capture_multicam_blocking()

    with (
        patch.object(acquisition.pluggy_pm.hook, "acq_before_get_video", side_effect=try_photo) as video,
        patch.object(acquisition.pluggy_pm.hook, "acq_before_shot") as before,
        patch.object(acquisition.pluggy_pm.hook, "acq_after_shot") as after,
    ):
        path = service.start_recording()
        try:
            video.assert_called_once()
            before.assert_called_once()
            after.assert_not_called()
            assert "capture" not in driver.calls
        finally:
            service.stop_recording()
            path.unlink(missing_ok=True)
        after.assert_called_once()


@pytest.mark.parametrize("video", [False, True])
def test_failed_hook_releases_camera(_service_with_fake, video):
    service, _ = _service_with_fake
    with (
        patch.object(acquisition.pluggy_pm.hook, "acq_before_shot", side_effect=RuntimeError("broken hook")),
        patch.object(acquisition.pluggy_pm.hook, "acq_after_shot") as after,
        pytest.raises(RuntimeError, match="broken hook"),
    ):
        if video:
            service.start_recording()
        else:
            service.capture_still_blocking()
    after.assert_called_once()
    service.capture_still_blocking().unlink()


def test_source_read_does_not_change_photo_countdown():
    driver = FakeDriver()
    driver.can_preview_in_still_mode = True
    with running_session(driver) as (session, loop):
        session.prepare_still()
        assert wait_until(lambda: session.stats().mode == "still")
        with pytest.raises(TimeoutError):
            loop.run(session.next_source(None, 0.1))
        assert driver.reads > 0
        assert session.stats().mode == "still"
        assert "PREVIEW" not in driver.calls


def test_failed_recorder_releases_session_before_stop(_service_with_fake):
    service, driver = _service_with_fake
    path = service.start_recording()
    try:
        driver.picture = lambda: JpegPicture(b"broken")
        recorder = service._recorder
        assert recorder and recorder._thread
        recorder._thread.join(timeout=3)
        assert not recorder._thread.is_alive()
        driver.picture = lambda: JpegPicture(JPEG)
        service.capture_still_blocking().unlink()
    finally:
        with pytest.raises(RecordingFailed):
            service.stop_recording()
        path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_cancelled_photo_keeps_reservation_until_hook_returns(_service_with_fake):
    service, driver = _service_with_fake
    entered, finish, cleaned = threading.Event(), threading.Event(), threading.Event()

    def before():
        entered.set()
        assert finish.wait(5)

    with (
        patch.object(service, "_before_still", side_effect=before),
        patch.object(acquisition.pluggy_pm.hook, "acq_after_shot", side_effect=cleaned.set),
    ):
        shot = asyncio.create_task(service.capture_still())
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            shot.cancel()
            with pytest.raises(asyncio.CancelledError):
                await shot
            with pytest.raises(CameraBusy):
                service.start_recording()
            assert not cleaned.is_set()
        finally:
            finish.set()
        assert await asyncio.to_thread(cleaned.wait, 2)

    assert "capture" not in driver.calls


def test_failed_video_start_keeps_reservation_through_cleanup(_service_with_fake, monkeypatch):
    service, _ = _service_with_fake
    assert service._recorder
    monkeypatch.setattr(service._recorder, "START_TIMEOUT", 0.15)

    def cleanup():
        with pytest.raises(CameraBusy):
            service.capture_still_blocking()

    with (
        patch.object(service._recorder, "_start_stream", side_effect=RuntimeError("encoder failed")),
        patch.object(acquisition.pluggy_pm.hook, "acq_after_shot", side_effect=cleanup) as after,
        pytest.raises(RuntimeError, match="did not start"),
    ):
        service.start_recording()
    after.assert_called_once()
    service.capture_still_blocking().unlink()
