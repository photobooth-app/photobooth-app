"""Hands the newest preview frame to any number of consumers."""

import asyncio
import itertools
from collections.abc import Callable
from dataclasses import dataclass

from ...utils.exceptions import BackendNotRunning
from .driver import Mode, Picture
from .encoder import PreviewEncoder
from .framerate import FrameRateLimiter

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
    mode: Mode = Mode.PREVIEW

    @property
    def timestamp(self) -> float:
        return self.picture.timestamp


class FrameHub:
    """One latest picture per view. Only JPEG consumers trigger encoding, on the camera loop, limited to their framerate."""

    def __init__(
        self,
        num_views: int,
        encoder: PreviewEncoder,
        orientation: int,
        on_preview: Callable[[int | None, Exception | None], None],
        framerate: int | None = None,
    ):
        # pictures encoded per second at most, others are skipped. Per view, like the encoding jobs
        self._framerate = framerate
        self._limiters: dict[int | None, FrameRateLimiter] = {}
        self._on_preview = on_preview
        self._generation = 0
        self._encoder = encoder
        self._orientation = orientation
        self._latest: list[SourceFrame | None] = [None] * num_views
        self._published = [asyncio.Event() for _ in range(num_views)]
        # A picture with view=None is shared across all views, including its encoding.
        self._jobs: dict[int | None, tuple[int, asyncio.Task[Frame | None]]] = {}
        self._closed = False

    def publish(self, picture: Picture, mode: Mode = Mode.PREVIEW):
        frame = SourceFrame(picture, next_seq(), self._orientation, mode)
        for index in range(len(self._latest)) if picture.view is None else [picture.view]:
            self._latest[index] = frame
            published, self._published[index] = self._published[index], asyncio.Event()
            published.set()

    async def _encode(self, source: SourceFrame) -> Frame | None:
        """Report success or failure once, even when several clients await this picture."""
        try:
            jpeg = await asyncio.wrap_future(self._encoder.encode(source.picture))
        except Exception as exc:
            self._on_preview(source.picture.view, exc)
            return None

        self._on_preview(source.picture.view, None)
        return Frame(jpeg, source.seq, source.timestamp)

    def clear(self):
        self._generation += 1
        self._latest = [None] * len(self._latest)
        for _, task in self._jobs.values():
            task.cancel()
        self._jobs.clear()
        self._limiters.clear()

    def close(self):
        self._closed = True
        self.clear()
        self._encoder.close()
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

    async def next_source(self, view: int, after: int | None, timeout: float, *, video_only: bool = True) -> SourceFrame:
        async with asyncio.timeout(timeout):
            # A read started before the switch can still finish in photo mode.
            while True:
                frame = await self._source(view, after)
                if not video_only or frame.mode is Mode.PREVIEW:
                    return frame
                after = frame.seq

    def _is_due(self, key: int | None, source: SourceFrame) -> bool:
        if self._framerate is None:
            return True

        limiter = self._limiters.get(key)
        if limiter is None:
            limiter = self._limiters[key] = FrameRateLimiter(self._framerate)

        return limiter.should_process_frame(round(source.timestamp * 1_000_000_000))

    async def next(self, view: int, after: int | None, timeout: float) -> Frame:
        async with asyncio.timeout(timeout):
            while True:
                source = await self._source(view, after)
                generation = self._generation
                key = source.picture.view
                job = self._jobs.get(key)
                if job is None or (job[0] != source.seq and job[1].done()):
                    if not self._is_due(key, source):
                        after = source.seq
                        continue
                    job = self._jobs[key] = (source.seq, asyncio.create_task(self._encode(source)))

                # wait() keeps the shared job alive if a client disconnects or times out.
                seq, task = job
                if not task.done():
                    await asyncio.wait([task])
                if self._closed:
                    raise BackendNotRunning("camera stopped")
                # clear() may have run after the job finished but before this client resumed.
                if generation == self._generation and seq == source.seq:
                    frame = task.result()
                    if frame is not None:
                        return frame
                after = seq
