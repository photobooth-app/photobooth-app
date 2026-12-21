import itertools
import logging
import threading
import time
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

try:
    from photobooth.services.backends.webcamv4l import WebcamV4lBackend
except ImportError:
    pytest.skip(reason="linuxpy not available", allow_module_level=True)

from photobooth.appconfig import appconfig
from photobooth.services.backends.abstractbackend import StillRequest
from photobooth.services.config.groups.cameras import GroupCameraV4l2
from photobooth.utils.enumerate import webcameras

from ..util import block_until_device_is_running, get_images

logger = logging.getLogger(name=None)


@pytest.fixture(autouse=True)
def run_around_tests():
    appconfig.reset_defaults()

    yield


@pytest.fixture(scope="module")
def backend_v4l():
    # setup
    backend = WebcamV4lBackend(GroupCameraV4l2())

    logger.info("probing for available cameras")
    _availableCameraIndexes = webcameras()
    if not _availableCameraIndexes:
        pytest.skip("no camera found, skipping test")

    cameraIndex = _availableCameraIndexes[0]
    backend._config.HIRES_CAM_RESOLUTION_WIDTH = 640
    backend._config.HIRES_CAM_RESOLUTION_HEIGHT = 480
    backend._config.CAM_RESOLUTION_WIDTH = 640
    backend._config.CAM_RESOLUTION_HEIGHT = 480

    logger.info(f"available camera indexes: {_availableCameraIndexes}")
    logger.info(f"using first camera index to test: {cameraIndex}")

    backend._config.device_identifier = cameraIndex

    # deliver
    backend.start()
    block_until_device_is_running(backend)
    yield backend
    backend.stop()


## tests


def test_optimize_mode(backend_v4l: WebcamV4lBackend):
    backend_v4l._handle_switchmode_still_mode()
    backend_v4l._handle_switchmode_video_mode()
    backend_v4l._handle_switchmode_standby()


def test_get_images_webcamv4l(backend_v4l: WebcamV4lBackend):
    # get lores and hires images from backend and assert
    backend_v4l._config.switch_to_high_resolution_for_stills = True
    # changing switch_to_high_resolution_for_stills may lead to immediate camera mode change that needs to be waited for
    block_until_device_is_running(backend_v4l)
    get_images(backend_v4l)


def test_get_images_webcamv4l_noswitch_lores(backend_v4l: WebcamV4lBackend):
    # get lores and hires images from backend and assert
    backend_v4l._config.switch_to_high_resolution_for_stills = False
    # changing switch_to_high_resolution_for_stills may lead to immediate camera mode change that needs to be waited for
    block_until_device_is_running(backend_v4l)
    get_images(backend_v4l)


def test_get_images_webcamv4l_yuvy(backend_v4l: WebcamV4lBackend):
    # get lores and hires images from backend and assert
    backend_v4l._config.pixel_format_fourcc = "YUYV"
    backend_v4l.stop()
    backend_v4l.start()
    block_until_device_is_running(backend_v4l)
    assert backend_v4l._capture
    if backend_v4l._capture.get_format().pixel_format != "YUYV":
        pytest.skip("the camera seems not to support YUYV")
    get_images(backend_v4l)


class _FakeCapture:
    """mimics linuxpy's VideoCapture: every stream session yields frames starting from frame_nb 0"""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def __iter__(self):
        for frame_nb in itertools.count():
            time.sleep(0.005)
            yield SimpleNamespace(frame_nb=frame_nb, flags=0)


@pytest.mark.parametrize(("switch_to_hires", "expected"), [(True, b"3840x2160"), (False, b"1920x1080")])
def test_still_mode_not_overwritten_by_livestream_request(monkeypatch: pytest.MonkeyPatch, switch_to_hires: bool, expected: bytes):
    """regression test for #822: livestream clients call request_video() continuously and might overwrite the
    requested still mode before the backend thread processes the still request."""
    config = GroupCameraV4l2(
        CAM_RESOLUTION_WIDTH=1920,
        CAM_RESOLUTION_HEIGHT=1080,
        HIRES_CAM_RESOLUTION_WIDTH=3840,
        HIRES_CAM_RESOLUTION_HEIGHT=2160,
        switch_to_high_resolution_for_stills=switch_to_hires,
        camera_standby_when_inactive=False,
    )
    backend = WebcamV4lBackend(config)
    backend._device = MagicMock()
    backend._capture = _FakeCapture()  # ty: ignore[invalid-assignment]

    resolutions: list[tuple[int, int]] = []
    monkeypatch.setattr(backend, "_set_mode", lambda width, height: resolutions.append((width, height)))
    # the "jpeg" written for the still contains the resolution the camera was set to when capturing
    monkeypatch.setattr(backend, "_frame_to_jpeg", lambda frame: "{}x{}".format(*resolutions[-1]).encode())

    # camera is streaming in video mode, then a still is requested...
    backend._mode_machine.process_switchmode("video")
    backend._mode_machine.request_still()
    req = StillRequest(uuid.uuid4(), subdevice_index=0)
    backend._hires_queue.append(req)
    # ...but a livestream client requests video again before the backend thread picks up the still request
    backend._mode_machine.request_video()

    thread = threading.Thread(target=backend.run_service, daemon=True)
    thread.start()
    try:
        with req.condition:
            assert req.condition.wait_for(lambda: req.result_file is not None, timeout=2.0)
    finally:
        backend._stop_event.set()
        thread.join(timeout=2.0)

    assert req.result_file
    assert req.result_file.read_bytes() == expected
    req.result_file.unlink()


def test_v4l_still_skips_corrupted_frame_without_leaking_tmp(monkeypatch: pytest.MonkeyPatch):
    from pathlib import Path

    from photobooth import TMP_PATH

    config = GroupCameraV4l2(
        switch_to_high_resolution_for_stills=False,
        flush_number_frames_after_switch=0,
        camera_standby_when_inactive=False,
    )
    backend = WebcamV4lBackend(config)
    backend._device = MagicMock()
    backend._capture = _FakeCapture()  # ty: ignore[invalid-assignment]
    monkeypatch.setattr(backend, "_set_mode", lambda width, height: None)

    calls = 0

    def flaky_frame_to_jpeg(frame):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise ValueError("Camera delivered an invalid frame (ERROR flag set)")
        return b"valid-jpeg"

    monkeypatch.setattr(backend, "_frame_to_jpeg", flaky_frame_to_jpeg)

    before_tmp = {p.resolve() for p in Path(TMP_PATH).glob("*_v4l2_*.jpg")}
    req = StillRequest(uuid.uuid4(), subdevice_index=0)
    backend._hires_queue.append(req)

    thread = threading.Thread(target=backend.run_service, daemon=True)
    thread.start()
    try:
        with req.condition:
            assert req.condition.wait_for(lambda: req.result_file is not None, timeout=2.0)
    finally:
        backend._stop_event.set()
        thread.join(timeout=2.0)

    assert calls >= 2
    assert req.result_file is not None
    assert req.result_file.read_bytes() == b"valid-jpeg"
    after_tmp = {p.resolve() for p in Path(TMP_PATH).glob("*_v4l2_*.jpg")}
    # Only the single valid file should exist in tmp (no leaked empty file from the failed frame)
    assert after_tmp - before_tmp == {req.result_file.resolve()}
    req.result_file.unlink()

    backend.teardown_resource()
    assert backend._device is None
    assert backend._capture is None
