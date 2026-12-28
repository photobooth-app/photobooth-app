from itertools import accumulate
from unittest.mock import patch

import pytest

from photobooth.services.camera.framerate import Framerate, FrameRateLimiter


def test_frames_with_the_same_timestamp():
    """the clock of Windows is too coarse to tell apart frames arriving together"""
    framerate = Framerate()

    with patch("photobooth.services.camera.framerate.time.monotonic_ns", return_value=1_000_000_000):
        framerate.add_frame()
        framerate.add_frame()

        assert framerate.fps == 0


@pytest.mark.parametrize("camera_fps", [10, 15, 20, 25, 30, 60])
@pytest.mark.parametrize("jitter_ns", [0, 1_000_000])
def test_limiter_keeps_the_target_rate_without_drift(camera_fps: int, jitter_ns: int):
    limiter = FrameRateLimiter(15)
    with patch("photobooth.services.camera.framerate.time.monotonic_ns") as clock:
        for second in range(10):
            accepted = 0
            for frame in range(camera_fps):
                jitter = -jitter_ns if frame % 2 else jitter_ns
                clock.return_value = (second + 1) * 1_000_000_000 + frame * 1_000_000_000 // camera_fps + jitter
                if limiter.should_process_frame():
                    accepted += 1
            early = accepted - min(camera_fps, 15)
            assert early == 0 or (second == 0 and early == 1)  # the schedule starts at the first frame, the next one may be early


def test_limiter_does_not_catch_up_after_a_stall():
    limiter = FrameRateLimiter(10)
    with patch("photobooth.services.camera.framerate.time.monotonic_ns") as clock:
        clock.side_effect = [ms * 1_000_000 for ms in (0, 100, 890, 891, 892, 990)]
        assert [limiter.should_process_frame() for _ in range(6)] == [True, True, True, False, False, True]


def test_limiter_keeps_every_frame_of_a_camera_running_at_the_target_rate():
    """a 30 fps webcam on a Pi delivers its frames 32, 32 and 36 ms apart"""
    limiter = FrameRateLimiter(30)

    assert all(limiter.should_process_frame(ms * 1_000_000) for ms in accumulate([32, 32, 36] * 100, initial=0))
