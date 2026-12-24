"""Hands the newest preview frame to any number of consumers."""

import asyncio
import itertools
from dataclasses import dataclass

from ...utils.exceptions import BackendNotRunning

# one numbering for all cameras: a consumer may ask for a newer frame after the services were restarted
_sequence = itertools.count(1)


def next_seq() -> int:
    return next(_sequence)


@dataclass(frozen=True)
class Frame:
    data: bytes  # JPEG, orientation applied
    seq: int
    timestamp: float  # time of capture, clock of time.monotonic()


class FrameHub:
    """Frames are never queued: a slow consumer skips frames. Only to be used within one event loop."""

    def __init__(self, num_views: int):
        self._latest: list[Frame | None] = [None] * num_views
        self._published: list[asyncio.Event] = [asyncio.Event() for _ in range(num_views)]
        self._closed = False

    def publish(self, view: int | None, data: bytes, timestamp: float):
        seq = next_seq()
        for index in range(len(self._latest)) if view is None else [view]:
            self._latest[index] = Frame(data, seq, timestamp)
            published, self._published[index] = self._published[index], asyncio.Event()
            published.set()

    def close(self):
        """wake up everybody waiting, there will be no more frames"""
        self._closed = True
        for published in self._published:
            published.set()

    async def next(self, view: int, after: int | None, timeout: float) -> Frame:
        """The newest frame having a higher seq than after. If after is None, the next one to be published."""
        if not (0 <= view < len(self._latest)):
            raise RuntimeError(f"streaming from subdevice={view} not possible because there are only {len(self._latest)} available.")

        if after is None:
            latest = self._latest[view]
            after = latest.seq if latest else 0

        async with asyncio.timeout(timeout):
            while True:
                if self._closed:
                    raise BackendNotRunning("camera stopped")

                latest = self._latest[view]
                if latest and latest.seq > after:
                    return latest

                await self._published[view].wait()
