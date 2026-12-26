import logging
import threading
from collections.abc import Callable

from .backoff import Backoff
from .stoppablethread import StoppableThread

logger = logging.getLogger(__name__)


class ResilientThread(StoppableThread):
    """
    A daemon thread that calls target, and calls it again after a failure, with growing pauses in between.
    target gets the thread and returns only once it is stopped.

    Like every thread it can be started once. A new one is needed to start again, so a thread left behind stays stopped.
    """

    def __init__(self, name: str, target: Callable[["ResilientThread"], None], backoff: Backoff | None = None):
        super().__init__(name=name, daemon=True)
        self._function = target
        self._backoff = backoff or Backoff()

    def run(self):
        while not self.stopped():
            try:
                self._function(self)
            except Exception as exc:
                logger.warning(f"{self.name} failed: {exc!r}")
                if self._backoff.is_new_error(exc):
                    logger.debug(f"{self.name} failed", exc_info=exc)

            if not self.stopped():
                delay = self._backoff.next_delay()
                logger.info(f"{self.name}: trying again in {delay}s")
                self.wait(delay)

    def connected(self):
        """to be called by target once it is up, a failure after a while starts over with the short pause"""
        self._backoff.connected()

    def wait(self, seconds: float) -> bool:
        """pause, ends early and returns True if the thread is stopped"""
        return self._stop_event.wait(seconds)

    def stop(self, timeout: float = 10):
        """
        Signal the thread to end and wait for it.
        At most timeout seconds: a call into hardware may never return, that must not hang the app.
        """
        super().stop()

        if self.is_alive() and self is not threading.current_thread():
            self.join(timeout)

            if self.is_alive():
                logger.critical(f"{self.name} did not stop within {timeout}s, leaving the blocked thread behind")
