import logging
import subprocess
import sys
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import pynng
import pytest
from wigglecam.dto import ImageMessage

from photobooth import TMP_PATH
from photobooth.services.backends.wigglecam import WigglecamBackend
from photobooth.services.config.groups.cameras import GroupCameraWigglecam, WigglecamNodes
from tests.tests.util import block_until_device_is_running, get_images

logger = logging.getLogger(name=None)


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


def test_wigglecam_default_subdevice_indices():
    cfg = GroupCameraWigglecam(
        index_cam_stills=2,
        index_cam_video=1,
        devices=[WigglecamNodes() for _ in range(3)],
    )
    backend = WigglecamBackend(cfg)
    assert backend._default_still_subdevice() == 2
    assert backend._default_video_subdevice() == 1


def test_wigglecam_capture_still_cleans_unused_files(monkeypatch: pytest.MonkeyPatch):
    cfg = GroupCameraWigglecam(
        index_cam_stills=1,
        index_cam_video=0,
        devices=[WigglecamNodes(), WigglecamNodes()],
    )
    backend = WigglecamBackend(cfg)
    backend._pub_trigger = MagicMock()
    backend._sub_hires = MagicMock()

    sent_job_id: list[uuid.UUID] = []

    def fake_send(payload: bytes):
        sent_job_id.append(uuid.UUID(bytes=payload))

    backend._pub_trigger.send.side_effect = fake_send

    responses_iter = None

    def fake_recv() -> bytes:
        nonlocal responses_iter
        if responses_iter is None:
            job_id = sent_job_id[0]
            responses_iter = iter(
                [
                    # out-of-range device_id must be ignored
                    ImageMessage(device_id=99, job_id=job_id, timestamp=1, jpg_bytes=b"bad").to_bytes(),
                    ImageMessage(device_id=0, job_id=job_id, timestamp=2, jpg_bytes=b"cam0").to_bytes(),
                    ImageMessage(device_id=1, job_id=job_id, timestamp=3, jpg_bytes=b"cam1").to_bytes(),
                ]
            )
        return next(responses_iter)

    backend._sub_hires.recv.side_effect = fake_recv

    still_path = backend._capture_still(1)
    try:
        assert still_path.is_file()
        assert still_path.read_bytes() == b"cam1"
        job_folder = Path(TMP_PATH, f"multicam_job_{sent_job_id[0]}")
        assert not job_folder.exists()
    finally:
        still_path.unlink(missing_ok=True)


def test_wigglecam_multicam_timeout_cleans_job_folder():
    cfg = GroupCameraWigglecam(devices=[WigglecamNodes(), WigglecamNodes()])
    backend = WigglecamBackend(cfg)
    backend._pub_trigger = MagicMock()
    backend._sub_hires = MagicMock()

    sent_job_id: list[uuid.UUID] = []
    backend._pub_trigger.send.side_effect = lambda payload: sent_job_id.append(uuid.UUID(bytes=payload))
    backend._sub_hires.recv.side_effect = pynng.exceptions.Timeout("timeout", 0)

    with pytest.raises(TimeoutError):
        backend._capture_multicam()

    job_folder = Path(TMP_PATH, f"multicam_job_{sent_job_id[0]}")
    assert not job_folder.exists()
