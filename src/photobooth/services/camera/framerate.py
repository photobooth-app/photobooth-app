import threading
import time
from collections import deque
from dataclasses import dataclass, field


@dataclass
class Framerate:
    """Thread-safe rolling-window FPS calculator."""

    _timestamps: deque[int] = field(default_factory=lambda: deque(maxlen=5))
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def add_frame(self) -> None:
        with self._lock:
            self._timestamps.append(time.monotonic_ns())

    @property
    def fps(self) -> int:
        with self._lock:
            # need at least 2 timestamps for fps calc
            if len(self._timestamps) < 2:
                return 0

            # invalidate outdated fps data after 1 sec of no frame received
            elapsed_since_last_add_frame = (time.monotonic_ns() - self._timestamps[-1]) * 1e-9
            if elapsed_since_last_add_frame > 1:
                self._timestamps.clear()

                return 0

            deltas = [self._timestamps[i] - self._timestamps[i - 1] for i in range(1, len(self._timestamps))]

        avg_delta_ns = sum(deltas) / len(deltas)
        if not avg_delta_ns:  # the clock of Windows is too coarse to tell apart frames arriving together
            return 0

        return int(round(1.0 / (avg_delta_ns * 1e-9), 0))

    def _remaining_ns(self, target_fps: int) -> int:
        """
        Return remaining nanoseconds until the next frame should be processed.
        Positive → too early (should wait or skip)
        Zero/negative → OK to process now
        """
        if target_fps <= 0:
            return 0  # unlimited FPS

        target_delta_ns = int(1e9 / target_fps)

        with self._lock:
            if not self._timestamps:
                return 0  # no history → allow first frame
            last_ts = self._timestamps[-1]

        now = time.monotonic_ns()
        elapsed = now - last_ts
        return target_delta_ns - elapsed

    def wait_until_fps(self, target_fps: int) -> None:
        """public api, blocking"""
        remaining = self._remaining_ns(target_fps)
        if remaining > 0:
            time.sleep(remaining / 1e9)


class FrameRateLimiter:
    """Select frames from a continuously read stream without blocking the camera thread."""

    def __init__(self, target_fps: int):
        if target_fps <= 0:
            raise ValueError("target_fps must be positive")
        self._interval_ns = 1_000_000_000 // target_fps
        # cameras running at the target rate deliver some frames early; the schedule still caps the average rate
        self._tolerance_ns = self._interval_ns // 4
        self._next_frame_ns: int | None = None

    def should_process_frame(self, timestamp_ns: int | None = None) -> bool:
        now = time.monotonic_ns() if timestamp_ns is None else timestamp_ns
        deadline = self._next_frame_ns
        if deadline is None or now - deadline >= self._interval_ns:
            deadline = now  # first frame or a missed interval, do not catch up after a stall
        elif now + self._tolerance_ns < deadline:
            return False

        # Keep the cadence even when the camera delivers a frame a little late.
        self._next_frame_ns = deadline + self._interval_ns
        return True
