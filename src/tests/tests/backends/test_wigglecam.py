import logging
import subprocess
import sys
import time

import pytest

from photobooth.services.backends.wigglecam import (
    _TRIGGER_HEADER,
    _TRIGGER_MAGIC,
    WigglecamBackend,
    _encode_capture_trigger,
    _validate_capture_timestamps,
)
from photobooth.services.config.groups.cameras import GroupCameraWigglecam, WigglecamNodes
from tests.tests.util import block_until_device_is_running, get_images

logger = logging.getLogger(name=None)


def test_capture_trigger_encodes_shared_future_timestamp():
    target_timestamp_ns = time.time_ns() + 500_000_000

    payload = _encode_capture_trigger(target_timestamp_ns)

    magic, encoded_target_ms, random_token = _TRIGGER_HEADER.unpack(payload)
    assert magic == _TRIGGER_MAGIC
    assert int.from_bytes(encoded_target_ms, "big") * 1_000_000 == target_timestamp_ns // 1_000_000 * 1_000_000
    assert len(random_token) == 7
    assert len(payload) == 16


def test_capture_timestamps_reject_adjacent_frames():
    with pytest.raises(RuntimeError, match="timestamps differ"):
        _validate_capture_timestamps({0: 1_000_000_000, 1: 1_125_000_000}, max_skew_ms=10)


def test_capture_timestamps_accept_synced_frames():
    _validate_capture_timestamps({0: 1_000_000_000, 1: 1_005_000_000}, max_skew_ms=10)


@pytest.fixture(scope="module")
def wiggle_node_proc():
    proc = subprocess.Popen([sys.executable, "-m", "wigglecam", "--device-id", "0", "--base-port", "5560"])
    yield proc
    proc.terminate()
    proc.wait()


@pytest.fixture(scope="module")
def backend_wigglecam():
    backend = WigglecamBackend(GroupCameraWigglecam(devices=[WigglecamNodes(description="wigglenodes", address="127.0.0.1", base_port=5560)]))

    backend.start()
    block_until_device_is_running(backend)
    yield backend
    backend.stop()


def test_virtual_camera_capture(wiggle_node_proc, backend_wigglecam: WigglecamBackend):
    get_images(backend_wigglecam)


def test_raises_illegal_indexes():  # backend_wigglecam: WigglecamBackend):
    backend = WigglecamBackend(GroupCameraWigglecam(devices=[]))
    with pytest.raises(RuntimeError):
        backend.setup_resource()

    backend = WigglecamBackend(GroupCameraWigglecam(devices=[WigglecamNodes()]))
    backend.setup_resource()

    backend = WigglecamBackend(GroupCameraWigglecam(devices=[WigglecamNodes()]))
    with pytest.raises(RuntimeError):
        backend._config.index_cam_stills = 1
        backend.setup_resource()

    backend = WigglecamBackend(GroupCameraWigglecam(devices=[WigglecamNodes()]))
    with pytest.raises(RuntimeError):
        backend._config.index_cam_video = 1
        backend.setup_resource()
