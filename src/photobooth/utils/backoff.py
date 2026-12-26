import time


class Backoff:
    """The pause between attempts, doubled with every failure in a row."""

    def __init__(self, initial: float = 2.0, maximum: float = 20.0, stable_after: float = 30.0):
        self.initial = initial
        self.maximum = maximum
        self.stable_after = stable_after  # a connection lasting this long starts over with the short pause
        self.attempts = 0  # failures in a row
        self._delay = initial
        self._connected_since: float | None = None
        self._last_error: str | None = None

    def connected(self):
        """to be called once an attempt succeeded"""
        self._connected_since = time.monotonic()

    def is_new_error(self, error: BaseException) -> bool:
        """
        to be called once per failure, before next_delay. False if it only repeats the one before, so logging can be kept short
        """
        if self._is_stable():
            self._last_error = None

        previous, self._last_error = self._last_error, f"{error.__class__.__name__}: {error}"
        return self._last_error != previous

    def next_delay(self) -> float:
        """to be called once per failure, returns how long to wait before the next attempt"""
        if self._is_stable():
            self.attempts = 0
            self._delay = self.initial
        self._connected_since = None

        self.attempts += 1
        delay = min(self._delay, self.maximum)
        self._delay = delay * 2  # not computed from attempts: 2.0 ** 1024 overflows, reached after some hours
        return delay

    def _is_stable(self) -> bool:
        return self._connected_since is not None and time.monotonic() - self._connected_since > self.stable_after
