"""Hands the newest preview frame to any number of consumers."""

import asyncio
import itertools
from dataclasses import dataclass

from ...utils.exceptions import BackendNotRunning
from .driver import Picture
from .encoder import PreviewEncoder

# one numbering for all cameras: a consumer may ask for a newer frame after the services were restarted
_sequence = itertools.count(1)


def next_seq() -> int:
    return next(_sequence)


@dataclass(frozen=True)
class Frame:
    data: bytes  # JPEG, orientation applied
    seq: int
    timestamp: float  # time of capture, clock of time.monotonic()


@dataclass(frozen=True)
class SourceFrame:
    picture: Picture
    seq: int
    orientation: int

    @property
    def timestamp(self) -> float:
        return self.picture.timestamp


class FrameHub:
    """One latest picture per view. Only JPEG consumers trigger encoding, on the camera loop."""

    def __init__(self, num_views: int, encoder: PreviewEncoder, orientation: int):
        self._encoder = encoder
        self._orientation = orientation
        self._latest: list[SourceFrame | None] = [None] * num_views
        self._published = [asyncio.Event() for _ in range(num_views)]
        # A picture with view=None is shared across all views, including its encoding.
        self._jobs: dict[int | None, tuple[int, asyncio.Future[Frame | None]]] = {}
        self._closed = False

    def publish(self, picture: Picture):
        frame = SourceFrame(picture, next_seq(), self._orientation)
        for index in range(len(self._latest)) if picture.view is None else [picture.view]:
            self._latest[index] = frame
            published, self._published[index] = self._published[index], asyncio.Event()
            published.set()

    def finish(self, seq: int, picture: Picture, jpeg: bytes | None) -> bool:
        """Ignore results from before a reconnect. A failed conversion makes consumers try the next picture."""
        job = self._jobs.get(picture.view)
        if job is None or job[0] != seq:
            return False
        job[1].set_result(Frame(jpeg, seq, picture.timestamp) if jpeg is not None else None)
        return True

    def clear(self):
        self._encoder.clear()
        self._latest = [None] * len(self._latest)
        for _, result in self._jobs.values():
            if not result.done():
                result.set_result(None)
        self._jobs.clear()

    def close(self):
        self._closed = True
        self.clear()
        for published in self._published:
            published.set()

    async def _source(self, view: int, after: int | None) -> SourceFrame:
        if not (0 <= view < len(self._latest)):
            raise RuntimeError(f"streaming from subdevice={view} not possible because there are only {len(self._latest)} available.")

        if after is None:
            latest = self._latest[view]
            after = latest.seq if latest else 0

        while not self._closed:
            latest = self._latest[view]
            if latest and latest.seq > after:
                return latest
            await self._published[view].wait()
        raise BackendNotRunning("camera stopped")

    async def next_source(self, view: int, after: int | None, timeout: float) -> SourceFrame:
        async with asyncio.timeout(timeout):
            return await self._source(view, after)

    async def next(self, view: int, after: int | None, timeout: float) -> Frame:
        async with asyncio.timeout(timeout):
            while True:
                source = await self._source(view, after)
                key = source.picture.view
                job = self._jobs.get(key)
                if job is None or (job[0] != source.seq and job[1].done()):
                    job = self._jobs[key] = (source.seq, asyncio.get_running_loop().create_future())
                    self._encoder.offer(source.picture, source.seq)

                # A client timing out must not cancel another client's conversion.
                seq, result = job
                frame = await asyncio.shield(result)
                if self._closed:
                    raise BackendNotRunning("camera stopped")
                if seq == source.seq and frame is not None:
                    return frame
                # A failed or older job finished. Ask for the latest picture after that job.
                after = seq
