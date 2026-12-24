"""LegacyCamera serves the backends that are not ported to a CameraDriver yet."""

import threading
from pathlib import Path
from unittest.mock import MagicMock

from photobooth.services.camera.legacy import LegacyCamera
from photobooth.services.camera.loop import CameraLoop


def test_photo_does_not_wait_for_the_live_view():
    release = threading.Event()
    backend = MagicMock()
    backend.wait_for_lores_image.side_effect = lambda **_: release.wait(5) and b"frame"
    backend.wait_for_still_file.return_value = Path("photo.jpg")

    loop = CameraLoop()
    camera = LegacyCamera(backend)
    try:
        frames = [loop.submit(camera.next_frame(None, None, 2.0)) for _ in range(40)]

        assert loop.submit(camera.capture_still(None)).result(timeout=1) == Path("photo.jpg")
    finally:
        release.set()
        for frame in frames:
            frame.result(timeout=5)
        camera.stop()
        loop.close()
