import io
import logging
import threading
import time
from collections.abc import Generator
from unittest import mock
from unittest.mock import patch

import pytest
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.plugins import pm as pluggy_pm
from photobooth.services.acquisition import AcquisitionService
from photobooth.services.camera.base import Camera, CameraStats
from photobooth.services.camera.driver import Mode
from photobooth.services.camera.session import CameraSession
from photobooth.utils.exceptions import CameraBusy, CameraUnavailable
from tests.tests.util import block_until_device_is_running, wait_until

logger = logging.getLogger(name=None)


@pytest.fixture(scope="module")
def _acqs() -> Generator[AcquisitionService, None, None]:
    acqs = AcquisitionService()
    acqs.start()
    yield acqs
    acqs.stop()


def test_getimage(_acqs: AcquisitionService):
    with Image.open(_acqs.capture_still_blocking()) as img:
        logger.info(img)
        img.verify()


def test_getimages_of_selected_camera(_acqs: AcquisitionService):
    with Image.open(_acqs.capture_still_blocking(appconfig.cameras.backend_stills_id, view=1)) as img:
        logger.info(img)
        img.verify()

    with Image.open(io.BytesIO(_acqs.next_frame_blocking(appconfig.cameras.backend_stills_id, view=1).data)) as img:
        logger.info(img)
        img.verify()


@pytest.mark.asyncio
async def test_async_api(_acqs: AcquisitionService):
    """awaited from a loop of its own, like from a router"""
    with Image.open(await _acqs.capture_still()) as img:
        img.verify()

    first = await _acqs.next_frame()
    second = await _acqs.next_frame(after=first.seq)
    assert second.seq > first.seq
    assert second.timestamp >= first.timestamp

    for file in await _acqs.capture_multicam():
        with Image.open(file) as img:
            img.verify()


def test_get_multicam_files(_acqs: AcquisitionService):
    for image in _acqs.capture_multicam_blocking():
        with Image.open(image) as img:
            logger.info(img)
            img.verify()


def test_getvideo(_acqs: AcquisitionService):
    """get video from service"""
    videopath = _acqs.start_recording()
    time.sleep(0.3)
    _acqs.stop_recording()

    logger.info(f"video stored to file {videopath}")
    assert videopath and videopath.is_file()


def test_a_recording_is_not_interrupted(_acqs: AcquisitionService):
    """nothing may switch or stop the camera of a video while it records"""
    _acqs.start_recording()
    try:
        with patch.object(pluggy_pm.hook, "acq_before_shot") as before_shot:
            with pytest.raises(CameraBusy):
                _acqs.capture_still_blocking()
            with pytest.raises(CameraBusy):
                _acqs.capture_multicam_blocking()
        before_shot.assert_not_called()  # no flash for a photo that is refused

        for mode in Mode:
            with pytest.raises(CameraBusy):
                _acqs.request_mode(appconfig.cameras.backend_video_id, mode)
    finally:
        _acqs.stop_recording()

    with Image.open(_acqs.capture_still_blocking()) as img:
        img.verify()


def test_a_recording_leaves_other_cameras_free(monkeypatch):
    cameras = appconfig.cameras.model_copy(deep=True)
    video = cameras.group_backends[0]
    still = video.model_copy(update={"id": "Still1"})
    cameras.group_backends = [video, still]
    cameras.backend_video_id = video.id
    cameras.backend_stills_id = still.id
    monkeypatch.setattr(appconfig, "cameras", cameras)
    service = AcquisitionService()
    service.start()
    try:
        service.start_recording()
        with Image.open(service.capture_still_blocking()) as img:
            img.verify()
        service.request_mode(still.id, Mode.STANDBY)
        with pytest.raises(CameraBusy):
            service.capture_still_blocking(video.id)
        service.stop_recording()
    finally:
        service.stop()


def test_failed_video_start_sets_the_lights_back(_acqs: AcquisitionService):
    """without a video there is no stop_recording(), which sends acq_after_shot otherwise"""
    with (
        patch.object(_acqs._recorder, "start_recording", side_effect=RuntimeError("no picture")),
        patch.object(pluggy_pm.hook, "acq_after_shot") as after_shot,
        pytest.raises(RuntimeError, match="no picture"),
    ):
        _acqs.start_recording()

    after_shot.assert_called_once_with()


def test_simulated_init_exceptions(_acqs: AcquisitionService):
    # test to ensure a failing backend doesnt break the whole system due to uncatched exceptions
    from photobooth.services.backends.virtualcamera import VirtualCameraDriver

    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(VirtualCameraDriver, "__init__", error_mock):
        aq = AcquisitionService()
        aq.start()

    try:
        assert aq.stats()[appconfig.cameras.backend_stills_id]["state"] == "failed"
        with pytest.raises(CameraUnavailable):
            aq.capture_still_blocking()
    finally:
        aq.stop()


def test_simulated_setup_device_exceptions(_acqs: AcquisitionService):
    # test to ensure a failing backend doesnt break the whole system due to uncatched exceptions
    from photobooth.services.backends.virtualcamera import VirtualCameraDriver

    failed = threading.Event()

    def fail(*args):
        failed.set()
        raise RuntimeError("mock error")

    with patch.object(VirtualCameraDriver, "open", fail):
        aq = AcquisitionService()
        aq.start()
        try:
            assert failed.wait(timeout=5)
            assert wait_until(lambda: aq.stats()[appconfig.cameras.backend_stills_id]["state"] == "reconnecting")
        finally:
            aq.stop()


def test_simulated_stop_exceptions(_acqs: AcquisitionService):
    # test to ensure a failing backend doesnt break the whole system due to uncatched exceptions
    from photobooth.services.backends.virtualcamera import VirtualCameraDriver

    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(VirtualCameraDriver, "close", error_mock):
        aq = AcquisitionService()
        aq.start()
        aq.stop()

    error_mock.assert_called()


def test_get_livestream_virtualcamera(_acqs: AcquisitionService):
    camera = _acqs.get_camera(appconfig.cameras.backend_video_id)
    assert isinstance(camera, CameraSession)
    block_until_device_is_running(camera)

    i = 0
    for i in range(10):  # frame is bytes
        frame = _acqs.next_frame_blocking(timeout=10).data
        i = i + 1

        # ensure we always receive a valid jpeg frame, nothing else.
        # in case the backend failed, we receive a substitute image
        assert frame.startswith(b"\xff\xd8\xff")

        if i == 5:
            # this should result in the session closing the camera, opening it again and continue to deliver
            camera.reconnect()

    assert i == 10


def test_running_backends_keep_their_assigned_roles(monkeypatch):
    cameras = appconfig.cameras.model_copy(deep=True)
    still = cameras.group_backends[0]
    disabled = still.model_copy(update={"id": "Disabled", "enabled": False})
    preview = still.model_copy(update={"id": "Preview1"})
    cameras.group_backends = [disabled, still, preview]
    cameras.backend_video_id = preview.id
    monkeypatch.setattr(appconfig, "cameras", cameras)
    service = AcquisitionService()
    first, second = mock.MagicMock(spec=Camera), mock.MagicMock(spec=Camera)
    first.name = second.name = "VirtualCamera"
    with (
        patch.object(service, "_load_camera", side_effect=[first, second]),
        patch("photobooth.services.acquisition.SoftwareVideoRecorder"),
    ):
        service.start()
    try:
        cameras.backend_video_id = still.id  # Saved without applying.
        service.next_frame_blocking()
        second.next_frame.assert_awaited_once_with(None, None, service.FRAME_TIMEOUT)
        service.next_frame_blocking(still.id, 1)
        first.next_frame.assert_awaited_once_with(1, None, service.FRAME_TIMEOUT)
        with pytest.raises(KeyError):
            service.get_camera(disabled.id)
    finally:
        service.stop()


def test_stats_keeps_multiple_backends_of_same_type(monkeypatch):
    cameras = appconfig.cameras.model_copy(deep=True)
    first_cfg = cameras.group_backends[0]
    second_cfg = first_cfg.model_copy(update={"id": "Virtual1"})
    cameras.group_backends = [first_cfg, second_cfg]
    monkeypatch.setattr(appconfig, "cameras", cameras)

    service = AcquisitionService()
    first, second = mock.MagicMock(spec=Camera), mock.MagicMock(spec=Camera)
    first.name = second.name = "VirtualCamera"
    first.stats.return_value = CameraStats("VirtualCamera", "video", 15)
    second.stats.return_value = CameraStats("VirtualCamera", "standby", 0)

    with (
        patch.object(service, "_load_camera", side_effect=[first, second]),
        patch("photobooth.services.acquisition.SoftwareVideoRecorder"),
    ):
        service.start()
    try:
        stats = service.stats()
        assert set(stats.keys()) == {first_cfg.id, second_cfg.id}
        assert stats[first_cfg.id]["mode"] == "video"
        assert stats[second_cfg.id]["mode"] == "standby"
    finally:
        service.stop()
