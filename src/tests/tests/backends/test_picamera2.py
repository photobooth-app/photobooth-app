import logging
import time
from unittest.mock import patch

import pytest

from photobooth.utils.helper import is_rpi

if not is_rpi():
    pytest.skip("platform not raspberry pi, test of backends skipped", allow_module_level=True)

from photobooth.appconfig import appconfig
from photobooth.services.backends.encoder.video import SoftwareVideoRecorder
from photobooth.services.backends.picamera2 import Picamera2Backend
from photobooth.services.config.groups.cameras import GroupCameraPicamera2

from ..util import block_until_device_is_running, frame_source, get_images

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture(scope="module")
def backend_picamera2():

    # setup
    backend = Picamera2Backend(GroupCameraPicamera2(optimized_lowlight_short_exposure=True))

    # deliver
    backend.start()
    block_until_device_is_running(backend)
    yield backend
    backend.stop()


## tests


def test_picamera2_switch_modes(backend_picamera2):
    assert backend_picamera2._picamera2

    with patch.object(backend_picamera2._picamera2, "switch_mode"):
        backend_picamera2._handle_switchmode_still_mode()
        backend_picamera2._picamera2.switch_mode.assert_called()

    with patch.object(backend_picamera2._picamera2, "switch_mode"):
        backend_picamera2._handle_switchmode_video_mode()
        backend_picamera2._picamera2.switch_mode.assert_called()

    with patch.object(backend_picamera2._picamera2, "switch_mode"):
        backend_picamera2._handle_switchmode_standby()
        backend_picamera2._picamera2.switch_mode.assert_not_called()


def test_getImages(backend_picamera2):
    get_images(backend_picamera2)


def test_get_video_picamera2(backend_picamera2):
    """get lores and hires images from backend and assert"""
    recorder = SoftwareVideoRecorder(frame_source(backend_picamera2.wait_for_lores_image), "Picamera2Backend")
    videopath = recorder.start_recording(video_framerate=5)
    time.sleep(2)
    recorder.stop_recording()

    logger.info(f"video stored to file {videopath}")
    assert videopath and videopath.is_file()
