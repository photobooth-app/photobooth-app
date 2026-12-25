import threading
import time

from photobooth.utils.backoff import Backoff
from photobooth.utils.resilientthread import ResilientThread


def test_runs_again_after_a_failure():
    runs = 0
    recovered = threading.Event()

    def target(thread: ResilientThread):
        nonlocal runs
        runs += 1
        if runs == 1:
            raise OSError("cable pulled")
        if runs == 2:
            return  # without being stopped, runs again as well
        recovered.set()
        thread.wait(5)

    thread = ResilientThread(name="flaky", target=target, backoff=Backoff(initial=0.01))
    thread.start()
    try:
        assert recovered.wait(3)
    finally:
        thread.stop()

    assert runs == 3
    assert not thread.is_alive()


def test_stop_does_not_wait_for_the_next_attempt():
    failed = threading.Event()

    def target(thread: ResilientThread):
        failed.set()
        raise OSError("not there")

    thread = ResilientThread(name="failing", target=target, backoff=Backoff(initial=20))
    thread.start()
    assert failed.wait(3)

    started = time.monotonic()
    thread.stop()

    assert time.monotonic() - started < 1
    assert not thread.is_alive()


def test_stop_returns_although_the_target_is_blocked():
    runs = 0
    blocked = threading.Event()
    release = threading.Event()

    def target(thread: ResilientThread):
        nonlocal runs
        runs += 1
        blocked.set()
        release.wait(10)  # like a call into the hardware that ignores the stop signal

    thread = ResilientThread(name="blocked", target=target)
    thread.start()
    assert blocked.wait(3)

    thread.stop(timeout=0.2)
    assert thread.is_alive()  # left behind

    release.set()
    thread.join(3)
    assert not thread.is_alive()
    assert runs == 1


def test_target_can_stop_its_own_thread():
    stopped = threading.Event()

    def target(thread: ResilientThread):
        thread.stop()  # does not wait for itself
        stopped.set()

    thread = ResilientThread(name="done", target=target)
    thread.start()

    assert stopped.wait(3)
    thread.join(3)
    assert not thread.is_alive()
