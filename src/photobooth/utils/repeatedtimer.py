"""
Repeat Timer in separate thread for tasks to be executed in intervals
"""

import logging
from threading import Event, Lock, Thread, current_thread

logger = logging.getLogger(__name__)

# The timer class was contributed by Itamar Shtull-Trauring
# 2023-10-30 change Thread.__init__(self) to THread.__init__(self, daemon=True)


class Timer(Thread):
    """Call a function after a specified number of seconds:

    t = Timer(30.0, f, args=None, kwargs=None)
    t.start()
    t.cancel()     # stop the timer's action if it's still waiting

    """

    def __init__(self, interval, function, args=None, kwargs=None):
        Thread.__init__(self, daemon=True)
        self.interval = interval
        self.function = function
        self.args = args if args is not None else []
        self.kwargs = kwargs if kwargs is not None else {}
        self.finished = Event()

    def cancel(self):
        """Stop the timer if it hasn't finished yet."""
        self.finished.set()

    def run(self):
        self.finished.wait(self.interval)
        if not self.finished.is_set():
            self.function(*self.args, **self.kwargs)
        self.finished.set()


class RepeatedTimer:
    """Run a function repeatedly at a fixed interval on a single daemon thread without overlapping ticks."""

    def __init__(self, interval: float, function, *args, **kwargs):
        self._lock = Lock()
        self._stop_event = Event()
        self._thread: Thread | None = None
        self.interval: float = interval
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.is_running = False

    def _run(self):
        while not self._stop_event.wait(self.interval):
            try:
                self.function(*self.args, **self.kwargs)
            except Exception:
                logger.exception("RepeatedTimer callback failed")

    def start(self):
        with self._lock:
            if self.is_running:
                return
            self._stop_event.clear()
            self._thread = Thread(target=self._run, name="RepeatedTimer", daemon=True)
            self._thread.start()
            self.is_running = True

    def stop(self):
        with self._lock:
            if not self.is_running:
                return
            self._stop_event.set()
            thread = self._thread
            self._thread = None
            self.is_running = False

        if thread and thread is not current_thread():
            thread.join()
