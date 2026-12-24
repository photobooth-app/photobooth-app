from unittest.mock import patch

from photobooth.services.camera.framerate import Framerate


def test_frames_with_the_same_timestamp():
    """the clock of Windows is too coarse to tell apart frames arriving together"""
    framerate = Framerate()

    with patch("photobooth.services.camera.framerate.time.monotonic_ns", return_value=1_000_000_000):
        framerate.add_frame()
        framerate.add_frame()

        assert framerate.fps == 0
