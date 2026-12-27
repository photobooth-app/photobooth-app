import io
import itertools
import logging
from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from PIL import Image

from photobooth.services.backends.virtualcamera import VirtualCameraDriver
from photobooth.services.camera.loop import CameraLoop
from photobooth.services.camera.session import CameraSession
from photobooth.services.config.groups.cameras import GroupCameraVirtual

from ..util import running_session

logger = logging.getLogger(name=None)


@pytest.fixture(scope="module")
def virtual() -> Generator[tuple[CameraSession, CameraLoop]]:
    with running_session(VirtualCameraDriver(GroupCameraVirtual())) as running:
        yield running


@pytest.mark.parametrize("hires_still", [False, True])
def test_get_images_virtualcamera(virtual: tuple[CameraSession, CameraLoop], hires_still: bool):
    session, loop = virtual
    assert isinstance(session.driver, VirtualCameraDriver)
    session.driver._config.emulate_hires_static_still = hires_still

    paths = [loop.run(session.capture_still(None), timeout=20), *loop.run(session.capture_multicam(), timeout=20)]
    frames = [loop.run(session.next_frame(view, None, 5), timeout=20).data for view in range(session.driver.num_views)]

    assert len(paths) == 1 + session.driver.num_views
    for image in [*paths, *(io.BytesIO(frame) for frame in frames)]:
        with Image.open(image) as img:
            img.verify()
    for path in paths:
        path.unlink()


def test_demo_video_is_extracted_again_if_changed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(VirtualCameraDriver, "extract_jpegs_from_video", lambda file_in, folder_out: (folder_out / "0000.jpg").touch())
    video, folder = tmp_path / "video.mp4", tmp_path / "frames"

    for content in (b"first", b"updated"):
        video.write_bytes(content)
        VirtualCameraDriver.ensure_extracted(video, folder)

        assert (folder / "extraction.done").read_text() == VirtualCameraDriver.file_hash(video)


@pytest.mark.parametrize("framerate", [5, 15, 25, 30])
def test_demo_video_keeps_its_speed(framerate: int):
    driver = VirtualCameraDriver(GroupCameraVirtual(framerate=framerate))
    driver._folder_image_source = MagicMock()
    driver._folder_image_source.iter = (str(number).encode() for number in itertools.count())

    images = [int(driver._next_image()) for _ in range(framerate)]  # one second

    # the 25 fps video is shown at its speed, faster framerates show every image
    assert images[-1] + 1 == pytest.approx(max(25, framerate), abs=1)


def test_virtual_camera_reads_jpegs_on_demand(tmp_path):
    from photobooth.services.backends.virtualcamera import FolderImageSource

    path = tmp_path / "frame.jpg"
    path.write_bytes(b"first")
    source = FolderImageSource(tmp_path)
    assert next(source.iter) == b"first"
    path.write_bytes(b"second")
    assert next(source.iter) == b"second"
    source.close()
