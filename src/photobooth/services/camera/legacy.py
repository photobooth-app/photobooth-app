"""Backends not yet ported to a CameraDriver. To be removed with the last of them."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ..backends.abstractbackend import AbstractBackend, BackendStats
from .base import Camera
from .driver import Mode
from .framehub import Frame, next_seq


class LegacyCamera(Camera):
    """The blocking calls of an AbstractBackend made awaitable."""

    def __init__(self, backend: AbstractBackend):
        self.backend = backend
        self.name = backend.__class__.__name__
        # separate threads, because waiting for the live view must not delay a photo
        self._preview_pool = ThreadPoolExecutor(max_workers=16, thread_name_prefix=f"legacy_preview_{self.name}")
        self._still_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix=f"legacy_still_{self.name}")

    def start(self):
        self.backend.start()

    def stop(self):
        try:
            self.backend.stop()
        finally:
            self._preview_pool.shutdown(wait=False, cancel_futures=True)
            self._still_pool.shutdown(wait=False, cancel_futures=True)

    async def capture_still(self, view: int | None) -> Path:
        return await asyncio.get_running_loop().run_in_executor(self._still_pool, lambda: self.backend.wait_for_still_file(index_subdevice=view))

    async def capture_multicam(self) -> list[Path]:
        return await asyncio.get_running_loop().run_in_executor(self._still_pool, self.backend.wait_for_multicam_files)

    async def next_frame(self, view: int | None, after: int | None, timeout: float) -> Frame:
        # the backend waits for the next image with its own timeout, so after and timeout are not used
        data = await asyncio.get_running_loop().run_in_executor(self._preview_pool, lambda: self.backend.wait_for_lores_image(index_subdevice=view))
        return Frame(data, next_seq(), time.monotonic())

    def request_mode(self, mode: Mode):
        mode_machine = self.backend._mode_machine
        if mode is Mode.STILL:
            mode_machine.request_still()
        elif mode is Mode.PREVIEW:
            mode_machine.request_video()
        else:
            mode_machine.request_standby()

    def is_interrupted(self) -> bool:
        mode_machine = self.backend._mode_machine
        return mode_machine.is_mode_change_pending or mode_machine.active_mode == "still"

    def is_running(self) -> bool:
        return self.backend.is_running()

    def stats(self) -> BackendStats:
        return self.backend.get_stats()
