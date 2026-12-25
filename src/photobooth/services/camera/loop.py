"""The event loop the cameras are served in."""

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import CancelledError, Future
from typing import Any, TypeVar

from ...utils.exceptions import BackendNotRunning

logger = logging.getLogger(__name__)

T = TypeVar("T")


class CameraLoop:
    """
    Runs in its own thread instead of the web server's loop: starting and stopping the app stays synchronous,
    and blocking work in the web part does not slow down the cameras.
    """

    DRAIN_TIMEOUT = 3.0  # seconds to wait on close for calls still in progress

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        # reentrant: the signal handler stopping the app runs on top of the main thread, which may be holding the lock
        self._lock = threading.RLock()
        self._closed = False
        self._thread = threading.Thread(name="camera_loop", target=self.loop.run_forever, daemon=True)
        self._thread.start()

    def submit(self, coro: Coroutine[Any, Any, T]) -> Future[T]:
        with self._lock:
            if not self._closed:
                try:
                    future = asyncio.run_coroutine_threadsafe(coro, self.loop)
                except RuntimeError:
                    if not self._closed:  # see below
                        raise
                else:
                    # The lock keeps other threads out, but a signal handler may have closed the loop during the call.
                    # A future not done by now is never going to be.
                    if not self._closed or future.done():
                        return future

            coro.close()
            raise BackendNotRunning("the cameras are stopped")

    def run(self, coro: Coroutine[Any, Any, T], timeout: float | None = None) -> T:
        """run in the camera loop and block until finished. Not to be called from within the camera loop."""
        try:
            return self.submit(coro).result(timeout)
        except CancelledError:
            raise BackendNotRunning("the cameras are stopped") from None

    async def run_async(self, coro: Coroutine[Any, Any, T]) -> T:
        """run in the camera loop and await from any other loop. Cancelling the caller cancels the coroutine."""
        future = self.submit(coro)
        try:
            return await asyncio.wrap_future(future)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if future.cancelled() and not (task and task.cancelling()):
                # not the caller was cancelled, but the camera loop is closing
                raise BackendNotRunning("the cameras are stopped") from None
            raise

    def call_soon(self, fn: Callable[..., object], *args):
        """thread-safe, ignored if closed"""
        with self._lock:
            if not self._closed:
                try:
                    self.loop.call_soon_threadsafe(fn, *args)
                except RuntimeError:
                    if not self._closed:  # closed by a signal handler during the call
                        raise

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True

        try:
            asyncio.run_coroutine_threadsafe(self._drain(), self.loop).result(self.DRAIN_TIMEOUT * 2)
        except Exception as exc:
            logger.warning(f"camera loop did not finish all calls: {exc!r}")

        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(timeout=self.DRAIN_TIMEOUT)
        if not self._thread.is_alive():
            self.loop.close()

    async def _drain(self):
        # everybody waiting for a result has to get one before the loop stops
        tasks = asyncio.all_tasks() - {asyncio.current_task()}
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=self.DRAIN_TIMEOUT)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.wait(pending, timeout=self.DRAIN_TIMEOUT)

        await asyncio.sleep(0)  # deliver the results to the waiting threads
