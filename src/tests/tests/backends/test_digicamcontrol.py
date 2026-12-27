import io
import logging
import math
import sys
from collections.abc import Generator
from pathlib import Path

import pytest
from PIL import Image

from photobooth import TMP_PATH
from photobooth.appconfig import appconfig
from photobooth.services.backends.digicamcontrol import DigicamcontrolClient, DigicamcontrolDriver
from photobooth.services.camera.driver import JpegPicture, Mode
from photobooth.services.config.groups.cameras import GroupCameraDigicamcontrol
from photobooth.utils.exceptions import CaptureFailed

from ..util import assert_discovery_does_not_disturb, connected_camera, running_session, wait_until
from .digicamcontrol_fake import FakeDigicamcontrol, jpeg

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture()
def fake() -> Generator[FakeDigicamcontrol]:
    with FakeDigicamcontrol() as digicamcontrol:
        yield digicamcontrol


def _driver(fake: FakeDigicamcontrol, **kwargs) -> DigicamcontrolDriver:
    driver = DigicamcontrolDriver(GroupCameraDigicamcontrol(base_url=fake.url, **kwargs))
    driver.POLL_INTERVAL = 0.02
    driver.PREVIEW_FRAMERATE = 100

    return driver


def _opened(fake: FakeDigicamcontrol) -> DigicamcontrolDriver:
    driver = _driver(fake)
    driver.open()

    return driver


def _photo_folders() -> list[Path]:
    return list(Path(TMP_PATH).glob("digicamcontrol_*/"))


def test_live_view_and_photos(fake: FakeDigicamcontrol):
    with running_session(_driver(fake, orientation="6: 90°")) as (session, loop):
        first = loop.run(session.next_frame(None, None, 5.0), timeout=10)
        with Image.open(io.BytesIO(first.data)) as img:
            assert img.size == (64, 48)

        for _ in range(2):  # both photos get the same name
            path = loop.run(session.capture_still(None), timeout=20)
            try:
                assert "digicamcontrol" in path.name
                with Image.open(path) as img:
                    assert img.size == (640, 480)
                    assert img.getexif()[0x0112] == 6  # EXIF orientation
            finally:
                path.unlink()

        after = loop.run(session.next_frame(None, first.seq, 5.0), timeout=10)
        assert after.seq > first.seq
        assert fake.requests.count("LiveViewWnd_Show") == 1

    assert not fake.window_open
    assert not _photo_folders()


def test_photo_from_standby_does_not_start_the_live_view(fake: FakeDigicamcontrol):
    with running_session(_driver(fake)) as (session, loop):
        session.AFTER_PHOTO_HOLD = 0.2
        loop.run(session.capture_still(None), timeout=20).unlink()

        assert wait_until(lambda: session.stats().mode == "standby")
        assert "LiveViewWnd_Show" not in fake.requests


def test_standby_stops_the_live_view(fake: FakeDigicamcontrol):
    with running_session(_driver(fake)) as (session, loop):
        loop.run(session.next_frame(None, None, 5.0), timeout=10)
        session.request_mode(Mode.STANDBY)

        assert wait_until(lambda: not fake.window_open)


def test_picture_of_an_earlier_live_view_is_not_shown(fake: FakeDigicamcontrol):
    fake.live_view_picture = old = jpeg("blue")
    fake.has_live_view = False  # not started yet
    driver = _opened(fake)

    driver.set_mode(Mode.PREVIEW)
    assert driver.read_preview(1) is None

    fake.streaming = True
    picture = driver.read_preview(1)
    assert isinstance(picture, JpegPicture)
    assert picture.data != old

    # digiCamControl delivers the last one again and again
    fake.streaming = False
    assert driver.read_preview(1) is None


def test_stalled_live_view_is_requested_again(fake: FakeDigicamcontrol):
    fake.live_view_survives_photo = False
    driver = _opened(fake)
    driver.LIVEVIEW_RESTART_AFTER = 0.1
    driver.set_mode(Mode.PREVIEW)
    assert driver.read_preview(1)

    driver.capture_still(0)
    assert driver.read_preview(1) is None

    assert wait_until(lambda: driver.read_preview(1) is not None)
    assert fake.requests.count("LiveViewWnd_Show") == 2


def test_unplugged_camera_is_noticed_by_the_live_view(fake: FakeDigicamcontrol):
    driver = _opened(fake)
    driver.LIVEVIEW_RESTART_AFTER = 0.1
    driver.set_mode(Mode.PREVIEW)
    assert driver.read_preview(1)

    fake.cameras = []
    fake.streaming = False

    with pytest.raises(ConnectionError, match="no camera"):
        wait_until(lambda: driver.read_preview(1) is not None)


def test_camera_without_live_view_still_takes_photos(fake: FakeDigicamcontrol):
    fake.has_live_view = False
    driver = _opened(fake)
    driver.LIVEVIEW_GIVE_UP_AFTER = 0.1

    driver.set_mode(Mode.PREVIEW)
    assert wait_until(lambda: driver.read_preview(1) is None and driver.stall_timeout == math.inf)
    assert driver.capture_still(0)
    driver.set_mode(Mode.PREVIEW)
    assert fake.requests.count("LiveViewWnd_Show") == 1  # it may open a dialog each time

    # it might have been the camera starting slowly
    fake.has_live_view = True
    driver.set_mode(Mode.STANDBY)
    driver.set_mode(Mode.PREVIEW)
    assert wait_until(lambda: driver.read_preview(1) is not None)
    assert driver.stall_timeout < math.inf


def test_answers_are_read_without_guessing_the_encoding(fake: FakeDigicamcontrol, caplog: pytest.LogCaptureFixture):
    client = DigicamcontrolClient(fake.url)
    with caplog.at_level(logging.DEBUG, logger="charset_normalizer"):
        assert client.cameras() == ["1234567"]
    client.close()

    assert not [record for record in caplog.records if record.name == "charset_normalizer"]


@pytest.mark.parametrize("raw_first", [True, False])
def test_raw_and_jpeg(fake: FakeDigicamcontrol, raw_first: bool):
    photo = jpeg("red", (320, 240))
    files = [("DSC_0001.NEF", b"raw"), ("DSC_0001.JPG", photo)]
    fake.files = files if raw_first else files[::-1]

    picture = _opened(fake).capture_still(0)

    assert isinstance(picture, JpegPicture)
    assert picture.data == photo


def test_late_raw_is_removed_before_the_next_photo(fake: FakeDigicamcontrol):
    fake.files = [("DSC_0001.JPG", jpeg("red")), ("DSC_0001.NEF", b"raw")]
    fake.transfer_time = 0.3  # the photo is returned before the RAW arrives
    driver = _opened(fake)

    driver.capture_still(0)
    assert wait_until(lambda: fake.last_captured == "DSC_0001.NEF")
    assert (fake.user_folder / "DSC_0001.NEF").exists()  # the folder was set back before it arrived
    assert not _photo_folders()


def test_folder_of_the_user_is_set_again_after_each_photo(fake: FakeDigicamcontrol):
    driver = _opened(fake)

    driver.capture_still(0)
    assert fake.folder == fake.user_folder

    fake.capture_error = "Unable to focus"
    with pytest.raises(CaptureFailed):
        driver.capture_still(0)
    assert fake.folder == fake.user_folder

    fake.capture_error = ""
    fake.folder = changed = fake.user_folder / "another session"  # by the user, between two photos
    driver.capture_still(0)
    assert fake.folder == changed


def test_folder_stays_until_a_late_photo_arrived(fake: FakeDigicamcontrol):
    driver = _opened(fake)
    driver.set_mode(Mode.PREVIEW)
    driver.PHOTO_TIMEOUT = 0.3
    fake.transfer_time = 1.0

    with pytest.raises(CaptureFailed, match="stored no photo"):
        driver.capture_still(0)
    driver.read_preview(1)
    assert fake.folder != fake.user_folder  # the photo is stored where the folder points once it arrives

    assert wait_until(lambda: driver.read_preview(1) is not None and fake.folder == fake.user_folder)


def test_closing_sets_the_folder_back_while_a_photo_is_on_its_way(fake: FakeDigicamcontrol):
    driver = _opened(fake)
    driver.PHOTO_TIMEOUT = 0.3
    fake.transfer_time = 1.0
    with pytest.raises(CaptureFailed, match="stored no photo"):
        driver.capture_still(0)

    driver.close()

    assert fake.folder == fake.user_folder


def test_folder_of_an_earlier_run_is_not_taken_for_the_users(fake: FakeDigicamcontrol):
    fake.folder = left_behind = Path(TMP_PATH, "digicamcontrol_killed").resolve()
    driver = _opened(fake)

    driver.capture_still(0)

    assert fake.folder != left_behind  # there is nothing to set it back to


def test_folder_that_cannot_be_set_back_does_not_fail_the_photo(fake: FakeDigicamcontrol, caplog: pytest.LogCaptureFixture):
    fake.refused_folder = fake.user_folder
    driver = _opened(fake)

    assert driver.capture_still(0)
    assert "cannot set the folder of digiCamControl back" in caplog.text

    fake.refused_folder = None
    driver.close()  # tried again
    assert fake.folder == fake.user_folder


def test_closing_without_server_after_a_photo():
    with FakeDigicamcontrol() as fake:
        fake.refused_folder = fake.user_folder  # so there is still something to do when closing
        driver = _opened(fake)
        driver.capture_still(0)

    driver.close()


@pytest.mark.parametrize(
    "files, message",
    [
        ([("DSC_0001.NEF", b"raw")], "raw-only"),
        ([], "stored no photo"),
    ],
)
def test_missing_jpeg_is_told(fake: FakeDigicamcontrol, files: list[tuple[str, bytes]], message: str):
    fake.files = files
    driver = _opened(fake)
    driver.PHOTO_TIMEOUT = 0.5

    with pytest.raises(CaptureFailed, match=message):
        driver.capture_still(0)


def test_jpeg_still_being_stored_is_not_taken_for_raw_only(fake: FakeDigicamcontrol):
    fake.tells_last_captured = False  # the file is there, but digiCamControl is not done with it
    driver = _opened(fake)
    driver.PHOTO_TIMEOUT = 0.5

    with pytest.raises(CaptureFailed, match="not finished storing"):
        driver.capture_still(0)


@pytest.mark.parametrize(
    ("names", "transfer_time", "message"),
    [
        pytest.param(["DSC_0001.JPG"], 1.2, "stored no photo", id="jpeg"),
        pytest.param(["DSC_0001.NEF", "DSC_0001.JPG"], 0.6, "raw-only", id="jpeg following the raw"),
    ],
)
def test_late_photo_is_not_taken_for_the_next_one(fake: FakeDigicamcontrol, names: list[str], transfer_time: float, message: str):
    driver = _opened(fake)
    driver.PHOTO_TIMEOUT = 0.9
    fake.files = [(name, jpeg("red")) for name in names]
    fake.transfer_time = transfer_time
    with pytest.raises(CaptureFailed, match=message):
        driver.capture_still(0)

    second = jpeg("blue")
    fake.files, fake.transfer_time = [("DSC_0002.JPG", second)], 0.5  # arrives after the late one
    driver.PHOTO_TIMEOUT = 5.0

    assert driver.capture_still(0).to_jpeg() == second
    assert not _photo_folders()


def test_no_photo_is_taken_while_the_previous_one_is_on_its_way(fake: FakeDigicamcontrol):
    driver = _opened(fake)
    driver.PHOTO_TIMEOUT = 0.3
    fake.transfer_time = 1.5

    with pytest.raises(CaptureFailed, match="stored no photo"):
        driver.capture_still(0)
    with pytest.raises(CaptureFailed, match="previous photo"):
        driver.capture_still(0)

    assert fake.requests.count("capture") == 1


def test_photo_that_never_arrives_is_given_up(fake: FakeDigicamcontrol):
    driver = _opened(fake)
    driver.PHOTO_TIMEOUT = driver.LATE_PHOTO_TIMEOUT = 0.3
    files, fake.files = fake.files, []
    with pytest.raises(CaptureFailed, match="stored no photo"):
        driver.capture_still(0)

    fake.files = files
    driver.PHOTO_TIMEOUT = 5.0

    assert driver.capture_still(0)


def test_failed_autofocus_keeps_the_camera_connected(fake: FakeDigicamcontrol):
    fake.capture_error = "Unable to focus"

    with running_session(_driver(fake)) as (session, loop):
        assert wait_until(session.is_running)
        with pytest.raises(CaptureFailed, match="Unable to focus"):
            loop.run(session.capture_still(None), timeout=20)

        fake.capture_error = ""
        loop.run(session.capture_still(None), timeout=20).unlink()

    assert fake.requests.count("list") == 2  # connected once, and checked after the failure


def test_photo_without_camera_connects_again(fake: FakeDigicamcontrol):
    driver = _driver(fake)
    driver.PHOTO_TIMEOUT = 0.2

    with running_session(driver) as (session, loop):
        assert wait_until(session.is_running)
        fake.cameras = []
        with pytest.raises(RuntimeError, match="no camera"):
            loop.run(session.capture_still(None), timeout=20)
        assert wait_until(lambda: not session.is_running())

        fake.cameras = ["1234567"]
        assert wait_until(session.is_running)
        driver.PHOTO_TIMEOUT = 5.0  # it was short for the photo that cannot arrive only
        loop.run(session.capture_still(None), timeout=20).unlink()


def test_open_tells_what_is_missing(fake: FakeDigicamcontrol):
    driver = _driver(fake)

    fake.cameras = []
    with pytest.raises(ConnectionError, match="no camera"):
        driver.open()

    fake.allow_actions = False
    with pytest.raises(ConnectionError, match="Allow interaction via webserver"):
        driver.open()

    driver.close()
    driver.close()


def test_close_without_server():
    with FakeDigicamcontrol() as fake:
        driver = _opened(fake)

    driver.close()  # the live view did not run, so there is nothing to tell


def test_dialog_of_digicamcontrol_does_not_stop_the_photos(fake: FakeDigicamcontrol):
    """the request to show the live view does not return until somebody confirms the message"""
    driver = _opened(fake)
    assert driver._client
    driver._client._timeout = 0.1
    fake.has_live_view = False
    fake.window_command_time = 0.3

    driver.set_mode(Mode.PREVIEW)
    assert driver.read_preview(1) is None
    assert driver.capture_still(0)


def test_files_arriving_too_late_are_removed(fake: FakeDigicamcontrol):
    folder = Path(TMP_PATH, "digicamcontrol_late")
    folder.mkdir()
    (folder / "DSC_0001.JPG").touch()

    _opened(fake)

    assert not _photo_folders()


def test_folder_with_special_characters(fake: FakeDigicamcontrol):
    folder = "C:\\Fotobox & Söhne\\tmp 100%+"

    assert DigicamcontrolClient(fake.url + "/").command("set", "session.folder", folder) == "OK"

    assert str(fake.folder) == folder


def test_discover(fake: FakeDigicamcontrol, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(GroupCameraDigicamcontrol.model_fields["base_url"], "default", fake.url)

    cameras = DigicamcontrolDriver.discover()
    assert [camera.value for camera in cameras] == [fake.url]
    assert "1234567" in cameras[0].label

    fake.cameras = []
    assert DigicamcontrolDriver.discover() == []


def test_discover_without_digicamcontrol(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(GroupCameraDigicamcontrol.model_fields["base_url"], "default", "http://127.0.0.1:1")

    assert DigicamcontrolDriver.discover() == []


@pytest.mark.skipif(sys.platform != "win32", reason="digiCamControl runs on Windows only")
def test_connected_camera():
    """with a real camera, needs digiCamControl running on this computer"""
    base_url = connected_camera(DigicamcontrolDriver)

    with running_session(DigicamcontrolDriver(GroupCameraDigicamcontrol(base_url=base_url)), retry_delay=1) as (session, loop):
        loop.run(session.next_frame(None, None, 15.0), timeout=20)
        assert_discovery_does_not_disturb(session, loop, base_url)

        path = loop.run(session.capture_still(None), timeout=20)
        with Image.open(path) as img:
            img.verify()
        path.unlink()
