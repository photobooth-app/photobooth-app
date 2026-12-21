import threading
import time

from photobooth.utils.repeatedtimer import RepeatedTimer


def test_repeated_timer_does_not_overlap_slow_callbacks():
    in_flight = 0
    max_in_flight = 0
    calls = 0
    done = threading.Event()
    lock = threading.Lock()

    def slow_cb():
        nonlocal in_flight, max_in_flight, calls
        with lock:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        time.sleep(0.06)
        with lock:
            in_flight -= 1
            calls += 1
            if calls >= 3:
                done.set()

    timer = RepeatedTimer(0.02, slow_cb)
    timer.start()
    try:
        assert done.wait(timeout=2)
    finally:
        timer.stop()

    assert max_in_flight == 1
    assert not timer.is_running


def test_repeated_timer_stop_prevents_zombie_ticks_and_allows_restart():
    started_cb = threading.Event()
    calls = 0

    def cb():
        nonlocal calls
        started_cb.set()
        time.sleep(0.04)
        calls += 1

    timer = RepeatedTimer(0.02, cb)
    timer.start()
    assert started_cb.wait(timeout=1)

    # Stop while callback is executing; stop() waits for it and no further ticks occur
    timer.stop()
    count_after_stop = calls
    time.sleep(0.1)
    assert calls == count_after_stop

    # Restart works cleanly
    restarted = threading.Event()
    timer.function = restarted.set
    timer.start()
    try:
        assert restarted.wait(timeout=1)
    finally:
        timer.stop()


def test_repeated_timer_continues_after_callback_exception():
    attempts = 0
    recovered = threading.Event()

    def flaky_cb():
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("transient error")
        recovered.set()

    timer = RepeatedTimer(0.02, flaky_cb)
    timer.start()
    try:
        assert recovered.wait(timeout=1)
    finally:
        timer.stop()

    assert attempts >= 2
