import logging
import os
import time
from collections.abc import Generator
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from PIL import Image

try:
    import gphoto2 as gp

    from photobooth.services.backends.gphoto2 import Gphoto2Driver
except ImportError:
    pytest.skip(reason="gphoto2 not available", allow_module_level=True)

from photobooth.appconfig import appconfig
from photobooth.services.camera.driver import JpegPicture, Mode
from photobooth.services.config.groups.cameras import Gphoto2Parameters, GroupCameraGphoto2
from photobooth.utils.exceptions import CaptureFailed

from ..util import running_session, wait_until

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture(scope="module")
def virtual_camera() -> Generator[None]:
    """the camera built into libgphoto2: takes photos, but has no live view"""
    # IOLIBS is set on import of gphoto2
    vusb_dir = os.environ.get("IOLIBS", "").replace("iolibs", "vusb")
    if not os.path.isdir(vusb_dir):
        pytest.skip("system installation does not support virtual camera!")

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setenv("IOLIBS", vusb_dir)
        monkeypatch.setenv("VCAMERADIR", os.path.join(os.path.dirname(__file__), "../../assets"))
        yield


def test_virtual_camera_takes_photos(virtual_camera):
    driver = Gphoto2Driver(GroupCameraGphoto2())

    with running_session(driver) as (session, loop):
        session.AFTER_PHOTO_HOLD = 0.2
        for _ in range(2):
            path = loop.run(session.capture_still(None), timeout=15)
            try:
                assert "gphoto2" in path.name
                with Image.open(path) as img:
                    img.verify()
            finally:
                path.unlink()

        # a camera for photos only goes to standby again, without streaming
        assert wait_until(lambda: session.stats().mode == "standby")


def test_missing_live_view_does_not_disturb_photos(virtual_camera):
    driver = Gphoto2Driver(GroupCameraGphoto2())

    with running_session(driver) as (session, loop):
        with pytest.raises(TimeoutError):
            loop.run(session.next_frame(None, None, 1.0), timeout=15)

        assert driver.stall_timeout == float("inf")
        assert session.is_running()
        loop.run(session.capture_still(None), timeout=15).unlink()


def test_discover_while_taking_photos(virtual_camera):
    """a camera in use is found as well, and does not mind"""
    [camera] = Gphoto2Driver.discover()
    driver = Gphoto2Driver(GroupCameraGphoto2(camera_model=camera.value))

    with running_session(driver) as (session, loop):
        # connected before the searching starts, which slows that down so much on macOS that the photo would time out
        loop.run(session.capture_still(None), timeout=15).unlink()

        photo = loop.submit(session.capture_still(None))
        searches = 0
        while not photo.done():
            assert Gphoto2Driver.discover() == [camera]
            searches += 1
            time.sleep(0.05)  # without a pause the camera hardly gets its turn

        assert searches
        photo.result(timeout=0).unlink()


def test_virtual_camera_settings(virtual_camera):
    config = GroupCameraGphoto2()
    config.parameterset_still.append(Gphoto2Parameters(name="iso", value="illegal"))
    config.parameterset_still.append(Gphoto2Parameters(name="not there", value="1"))
    driver = Gphoto2Driver(config)

    driver.open()
    try:
        for mode in (Mode.PREVIEW, Mode.STILL, Mode.STANDBY):
            driver.set_mode(mode)  # settings the camera rejects are ignored
    finally:
        driver.close()
        driver.close()  # closing twice is fine


def test_no_camera_found(monkeypatch: pytest.MonkeyPatch):
    camera = MagicMock()
    camera.init.side_effect = gp.GPhoto2Error(gp.GP_ERROR_MODEL_NOT_FOUND)
    monkeypatch.setattr(gp, "Camera", lambda: camera)
    driver = Gphoto2Driver(GroupCameraGphoto2())

    with pytest.raises(ConnectionError):
        driver.open()
    driver.close()


def _connect(monkeypatch: pytest.MonkeyPatch, *cameras: tuple[str, str]) -> MagicMock:
    """fake the cameras found by libgphoto2, returns the one the driver uses"""
    found = MagicMock()
    found.count.return_value = len(cameras)
    found.get_name.side_effect = lambda index: cameras[index][0]
    found.get_value.side_effect = lambda index: cameras[index][1]
    camera = MagicMock()
    camera_class = MagicMock(return_value=camera)
    camera_class.autodetect.return_value = found
    ports, abilities = MagicMock(), MagicMock()
    ports.return_value.lookup_path.side_effect = ports.return_value.__getitem__.side_effect = lambda value: value
    abilities.return_value.lookup_model.side_effect = abilities.return_value.__getitem__.side_effect = lambda value: value
    monkeypatch.setattr(gp, "Camera", camera_class)
    monkeypatch.setattr(gp, "PortInfoList", ports)
    monkeypatch.setattr(gp, "CameraAbilitiesList", abilities)

    return camera


def test_configured_model_is_used(monkeypatch: pytest.MonkeyPatch):
    camera = _connect(monkeypatch, ("Canon", "usb:001,004"), ("Nikon", "usb:001,007"))

    Gphoto2Driver(GroupCameraGphoto2(camera_model="Nikon")).open()

    camera.set_port_info.assert_called_once_with("usb:001,007")
    camera.set_abilities.assert_called_once_with("Nikon")
    camera.init.assert_called_once()


def test_first_camera_is_used_if_no_model_is_configured(monkeypatch: pytest.MonkeyPatch):
    camera = _connect(monkeypatch, ("Canon", "usb:001,004"))

    Gphoto2Driver(GroupCameraGphoto2()).open()

    camera.set_port_info.assert_not_called()
    camera.init.assert_called_once()


def test_other_camera_is_not_used_instead(monkeypatch: pytest.MonkeyPatch):
    camera = _connect(monkeypatch, ("Canon", "usb:001,004"))

    with pytest.raises(ConnectionError, match="Nikon.*Canon"):
        Gphoto2Driver(GroupCameraGphoto2(camera_model="Nikon")).open()

    camera.init.assert_not_called()


@pytest.mark.parametrize("standby", [True, False])
def test_camera_without_live_view_support(standby: bool, monkeypatch: pytest.MonkeyPatch):
    """the live view is not started for photos, and tried only once if somebody asks for it"""
    camera = MagicMock()
    camera.capture_preview.side_effect = gp.GPhoto2Error(gp.GP_ERROR_NOT_SUPPORTED)
    camera.get_abilities.return_value.operations = gp.GP_OPERATION_CAPTURE_IMAGE
    camera.wait_for_event.side_effect = _files("image.jpg") * 2
    camera.file_get.return_value = _camera_file((Path(__file__).parent / "../../assets/input_lores.jpg").read_bytes())
    monkeypatch.setattr(gp, "Camera", lambda: camera)
    driver = Gphoto2Driver(GroupCameraGphoto2(camera_standby_when_inactive=standby))

    with running_session(driver) as (session, loop):
        session.AFTER_PHOTO_HOLD = 0.2
        session.prepare_still()
        loop.run(session.capture_still(None), timeout=15).unlink()
        assert wait_until(lambda: session.stats().mode == ("standby" if standby else "still"))
        camera.capture_preview.assert_not_called()

        with pytest.raises(TimeoutError):
            loop.run(session.next_frame(None, None, 1.2), timeout=15)
        loop.run(session.capture_still(None), timeout=15).unlink()

        assert driver.stall_timeout == float("inf")
        assert camera.init.call_count == 1

    assert camera.capture_preview.call_count == 1


def test_live_view_works_even_if_not_listed(monkeypatch: pytest.MonkeyPatch):
    """libgphoto2 does not list the live view of several Sony cameras"""
    camera = MagicMock()
    camera.get_abilities.return_value.operations = gp.GP_OPERATION_CAPTURE_IMAGE
    camera.capture_preview.return_value = _camera_file((Path(__file__).parent / "../../assets/input_lores.jpg").read_bytes())
    monkeypatch.setattr(gp, "Camera", lambda: camera)

    with running_session(Gphoto2Driver(GroupCameraGphoto2())) as (session, loop):
        assert loop.run(session.next_frame(None, None, 5.0), timeout=15).data


@pytest.mark.parametrize(
    "parameter,widget,expected",
    [
        ("text", gp.GP_WIDGET_TEXT, "1"),
        ("radio", gp.GP_WIDGET_RADIO, "1"),
        ("toggle", gp.GP_WIDGET_TOGGLE, 1),
    ],
)
def test_settings_are_written_according_to_their_type(parameter: str, widget: int, expected):
    driver = Gphoto2Driver(GroupCameraGphoto2())
    driver._camera = MagicMock()
    child = driver._camera.get_config.return_value.get_child_by_name.return_value
    child.get_readonly.return_value = False
    child.get_type.return_value = widget
    child.get_choices.return_value = ["0", "1"]

    driver._configure([Gphoto2Parameters(name=parameter, value="1"), Gphoto2Parameters(name=parameter, value="0", enabled=False)])

    child.set_value.assert_called_once_with(expected)
    driver._camera.set_config.assert_called_once()


def test_warning_names_the_rejected_setting(caplog: pytest.LogCaptureFixture):
    driver = Gphoto2Driver(GroupCameraGphoto2())
    driver._camera = MagicMock()
    # as libgphoto2 reports a setting the camera does not have, without telling which one
    driver._camera.get_config.return_value.get_child_by_name.side_effect = gp.GPhoto2Error(gp.GP_ERROR_BAD_PARAMETERS)

    driver._configure([Gphoto2Parameters(name="viewfinder", value="1")])

    assert "'viewfinder' to '1'" in caplog.text


def _driver(**camera_behavior) -> Gphoto2Driver:
    """with a faked camera, to test what the virtual one cannot do"""
    driver = Gphoto2Driver(GroupCameraGphoto2())
    driver.ERROR_PAUSE = 0
    camera = MagicMock()
    camera.wait_for_event.return_value = (gp.GP_EVENT_TIMEOUT, None)
    camera.configure_mock(**camera_behavior)
    driver._camera = camera

    return driver


def _camera_file(data: bytes) -> MagicMock:
    camera_file = MagicMock()
    camera_file.get_data_and_size.return_value = data

    return camera_file


SILENCE = (gp.GP_EVENT_TIMEOUT, None)


def _added(name: str) -> tuple:
    return (gp.GP_EVENT_FILE_ADDED, SimpleNamespace(folder="/", name=name))


def _files(*names: str) -> list:
    """the events of a photo: nothing left over from before, then the files"""
    return [SILENCE, (gp.GP_EVENT_UNKNOWN, None), *map(_added, names), (gp.GP_EVENT_CAPTURE_COMPLETE, None)]


@pytest.mark.parametrize(
    "events",
    [
        pytest.param([SILENCE, SILENCE, SILENCE, _added("image.jpg"), SILENCE], id="silent during a long exposure"),
        pytest.param([SILENCE, _added("image.nef"), SILENCE, _added("image.jpg"), SILENCE], id="jpeg long after the raw"),
        pytest.param(
            [_added("earlier.jpg"), (gp.GP_EVENT_CAPTURE_COMPLETE, None), SILENCE, _added("image.jpg"), SILENCE],
            id="photo of an earlier attempt left over",
        ),
    ],
)
def test_the_photo_of_this_trigger_is_taken(events: list):
    driver = _driver(**{"wait_for_event.side_effect": events, "file_get.return_value": _camera_file(b"photo")})

    picture = driver.capture_still(0)

    assert isinstance(picture, JpegPicture)
    assert driver._camera
    assert driver._camera.file_get.call_args.args[:2] == ("/", "image.jpg")
    driver._camera.trigger_capture.assert_called_once()


@pytest.mark.parametrize("event", [SILENCE, (gp.GP_EVENT_UNKNOWN, None)], ids=["silent camera", "camera reporting all the time"])
def test_camera_delivering_no_photo(event: tuple):
    driver = _driver(**{"wait_for_event.return_value": event})
    driver.PHOTO_TIMEOUT = driver.MAX_DROP_TIME = 0.05

    with pytest.raises(CaptureFailed, match="no photo"):
        driver.capture_still(0)

    assert driver._camera
    driver._camera.trigger_capture.assert_called_once()


def test_live_view_pictures():
    driver = _driver(**{"capture_preview.return_value": _camera_file(b"frame")})

    picture = driver.read_preview(1.0)

    assert isinstance(picture, JpegPicture)
    assert picture.data == b"frame"


@pytest.mark.parametrize(("camera_ms", "interval_ms"), [(30, 100), (150, 150)])
def test_live_view_is_requested_at_the_configured_framerate(camera_ms: int, interval_ms: int, monkeypatch: pytest.MonkeyPatch):
    now = 1_000_000_000  # ns
    requested: list[int] = []

    def sleep(seconds: float):
        nonlocal now
        now += round(seconds * 1e9)

    def capture_preview():
        requested.append(now)
        sleep(camera_ms / 1000)
        return _camera_file(b"frame")

    monkeypatch.setattr("photobooth.services.camera.framerate.time", SimpleNamespace(monotonic_ns=lambda: now, sleep=sleep))
    driver = _driver(**{"capture_preview.side_effect": capture_preview})
    driver._config.framerate = 10

    for _ in range(4):
        assert driver.read_preview(1.0)

    # a slow camera is not slowed down any further
    assert [(b - a) / 1e6 for a, b in zip(requested, requested[1:], strict=False)] == pytest.approx([interval_ms] * 3)


def test_live_view_errors_reconnect_only_if_they_persist():
    driver = _driver(**{"capture_preview.side_effect": gp.GPhoto2Error(gp.GP_ERROR_CAMERA_BUSY)})

    for _ in range(driver.MAX_PREVIEW_FAILURES):
        assert driver.read_preview(1.0) is None
    with pytest.raises(RuntimeError):
        driver.read_preview(1.0)


@pytest.mark.parametrize(("error", "reconnects"), [(gp.GP_ERROR, False), (gp.GP_ERROR_IO, True)])
def test_failing_live_view_of_a_camera_not_known_to_have_one(error: int, reconnects: bool):
    """reconnecting again and again would disturb the photos"""
    driver = _driver(**{"capture_preview.side_effect": gp.GPhoto2Error(error)})
    driver._preview_expected = False

    for _ in range(driver.MAX_PREVIEW_FAILURES):
        assert driver.read_preview(1.0) is None

    if reconnects:
        with pytest.raises(RuntimeError):
            driver.read_preview(1.0)
    else:
        for _ in range(3):
            assert driver.read_preview(1.0) is None
        assert driver.stall_timeout == float("inf")
        assert driver._camera
        assert driver._camera.capture_preview.call_count == driver.MAX_PREVIEW_FAILURES + 1


def test_jpeg_is_picked_if_raw_is_shot_too():
    driver = _driver(
        **{"wait_for_event.side_effect": _files("image.nef", "image.JPG"), "file_get.return_value": _camera_file(b"photo")},
    )

    picture = driver.capture_still(0)

    assert isinstance(picture, JpegPicture)
    assert picture.data == b"photo"
    assert driver._camera
    assert driver._camera.file_get.call_args.args[:2] == ("/", "image.JPG")


@pytest.mark.parametrize("failure", ["trigger", "no_jpeg", "download"])
def test_failed_photo(failure: str):
    driver = _driver(**{"wait_for_event.side_effect": _files("image.nef" if failure == "no_jpeg" else "image.jpg")})
    assert driver._camera
    if failure == "trigger":
        driver._camera.trigger_capture.side_effect = gp.GPhoto2Error(gp.GP_ERROR)  # e.g. no focus
    elif failure == "download":
        driver._camera.file_get.side_effect = gp.GPhoto2Error(gp.GP_ERROR_CAMERA_BUSY)

    with pytest.raises(CaptureFailed, match="raw-only" if failure == "no_jpeg" else "could not"):
        driver.capture_still(0)


def test_lost_camera_during_a_photo_is_connected_again():
    driver = _driver(**{"trigger_capture.side_effect": gp.GPhoto2Error(gp.GP_ERROR_IO_USB_FIND)})

    with pytest.raises(gp.GPhoto2Error):
        driver.capture_still(0)
