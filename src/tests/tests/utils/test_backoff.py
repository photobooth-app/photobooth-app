import time

from photobooth.utils.backoff import Backoff


def test_delay_doubles_up_to_the_maximum():
    backoff = Backoff(initial=2, maximum=20)

    assert [backoff.next_delay() for _ in range(6)] == [2, 4, 8, 16, 20, 20]
    assert backoff.attempts == 6


def test_delay_starts_over_after_a_stable_connection():
    backoff = Backoff(initial=2, maximum=20, stable_after=0.05)
    backoff.next_delay()
    backoff.next_delay()

    backoff.connected()
    assert backoff.next_delay() == 8  # lost right away, keep waiting longer

    backoff.connected()
    time.sleep(0.1)
    assert backoff.next_delay() == 2
    assert backoff.attempts == 1


def test_many_failures_do_not_overflow():
    backoff = Backoff(initial=2.0, maximum=20.0)

    for _ in range(2000):
        assert backoff.next_delay() <= 20


def test_only_a_repeated_error_is_not_new():
    backoff = Backoff(stable_after=0.05)

    assert backoff.is_new_error(RuntimeError("not there"))
    assert not backoff.is_new_error(RuntimeError("not there"))
    assert backoff.is_new_error(OSError("not there"))
    assert backoff.is_new_error(OSError("something else"))

    backoff.connected()
    assert not backoff.is_new_error(OSError("something else"))  # lost right away

    backoff.connected()
    time.sleep(0.1)
    assert backoff.is_new_error(OSError("something else"))
    backoff.next_delay()
