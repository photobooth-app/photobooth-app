import io
import logging
import time
from collections.abc import Generator
from unittest import mock
from unittest.mock import patch

import pytest
from PIL import Image

from photobooth.appconfig import appconfig
from photobooth.services.acquisition import AcquisitionService
from tests.tests.util import block_until_device_is_running

logger = logging.getLogger(name=None)


@pytest.fixture(scope="module")
def _acqs() -> Generator[AcquisitionService, None, None]:
    acqs = AcquisitionService()
    acqs.start()
    yield acqs
    acqs.stop()


def test_getimage(_acqs: AcquisitionService):
    with Image.open(_acqs.wait_for_still_file()) as img:
        logger.info(img)
        img.verify()


def test_getimages_directlyaccess_backends(_acqs: AcquisitionService):
    with Image.open(_acqs.get_backend(appconfig.cameras.backend_stills_id).wait_for_still_file()) as img:
        logger.info(img)
        img.verify()

    with Image.open(io.BytesIO(_acqs.get_backend(appconfig.cameras.backend_stills_id).wait_for_lores_image())) as img:
        logger.info(img)
        img.verify()


def test_get_multicam_files(_acqs: AcquisitionService):
    for image in _acqs.wait_for_multicam_files():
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


def test_simulated_init_exceptions(_acqs: AcquisitionService):
    # test to ensure a failing backend doesnt break the whole system due to uncatched exceptions
    from photobooth.services.backends.virtualcamera import VirtualCameraBackend

    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(VirtualCameraBackend, "__init__", error_mock):
        try:
            _: AcquisitionService = AcquisitionService()
        except Exception as exc:
            raise AssertionError(f"'VirtualCameraBackend' raised an exception, but it should fail in silence {exc}") from exc


def test_simulated_setup_device_exceptions(_acqs: AcquisitionService):
    # test to ensure a failing backend doesnt break the whole system due to uncatched exceptions
    from photobooth.services.backends.virtualcamera import VirtualCameraBackend

    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(VirtualCameraBackend, "setup_resource", error_mock):
        try:
            aq: AcquisitionService = AcquisitionService()
            aq.start()

        except Exception as exc:
            raise AssertionError(f"'VirtualCameraBackend' raised an exception, but it should fail in silence {exc}") from exc

        # stop to ensure the threads are stopped if there are any.
        aq.stop()


def test_simulated_stop_exceptions(_acqs: AcquisitionService):
    # test to ensure a failing backend doesnt break the whole system due to uncatched exceptions
    from photobooth.services.backends.virtualcamera import VirtualCameraBackend

    error_mock = mock.MagicMock()
    error_mock.side_effect = Exception("mock error")

    with patch.object(VirtualCameraBackend, "stop", error_mock):
        try:
            aq: AcquisitionService = AcquisitionService()
            aq.stop()

        except Exception as exc:
            raise AssertionError(f"'VirtualCameraBackend' raised an exception, but it should fail in silence {exc}") from exc


def test_get_livestream_virtualcamera(_acqs: AcquisitionService):
    block_until_device_is_running(_acqs._video_backend)

    i = 0
    for i in range(10):  # frame is bytes
        frame = _acqs.wait_for_lores_image()
        i = i + 1

        # ensure we always receive a valid jpeg frame, nothing else.
        # in case the backend failed, we receive a substitute image
        assert frame.startswith(b"\xff\xd8\xff")

        if i == 5:
            # trigger virtual camera to send fault flag - this should result in supervisor stopping device, restart and continue deliver
            _acqs._video_backend.recover()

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
    first, second = mock.MagicMock(), mock.MagicMock()
    with (
        patch.object(service, "_import_backend", return_value=mock.Mock(side_effect=[first, second])),
        patch("photobooth.services.acquisition.SoftwareVideoRecorder"),
    ):
        service.start()
    try:
        cameras.backend_video_id = still.id  # Saved without applying.
        service.wait_for_lores_image()
        second.wait_for_lores_image.assert_called_once_with(index_subdevice=None)
        service.wait_for_lores_image(still.id, 1)
        first.wait_for_lores_image.assert_called_once_with(index_subdevice=1)
        with pytest.raises(KeyError):
            service.get_backend(disabled.id)
    finally:
        service.stop()


def test_stats_keeps_multiple_backends_of_same_type(monkeypatch):
    from photobooth.services.backends.abstractbackend import BackendStats

    cameras = appconfig.cameras.model_copy(deep=True)
    first_cfg = cameras.group_backends[0]
    second_cfg = first_cfg.model_copy(update={"id": "Virtual1"})
    cameras.group_backends = [first_cfg, second_cfg]
    monkeypatch.setattr(appconfig, "cameras", cameras)

    service = AcquisitionService()
    first, second = mock.MagicMock(), mock.MagicMock()
    first.__str__.return_value = "VirtualCameraBackend"
    second.__str__.return_value = "VirtualCameraBackend"
    first.get_stats.return_value = BackendStats("VirtualCameraBackend", "video", 15)
    second.get_stats.return_value = BackendStats("VirtualCameraBackend", "standby", 0)

    with (
        patch.object(service, "_import_backend", return_value=mock.Mock(side_effect=[first, second])),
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
