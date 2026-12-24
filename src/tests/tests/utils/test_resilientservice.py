import threading

from photobooth.utils.resilientservice import (
    PermanentFault,
    QuietCrashReporter,
    ResilientService,
    VerboseCrashReporter,
)


class _FlakyService(ResilientService):
    def __init__(self, fail_runs: int = 1, permanent: bool = False):
        super().__init__(retry_delay=0.02, max_backoff=0.1)
        self.fail_runs = fail_runs
        self.permanent = permanent
        self.setup_count = 0
        self.teardown_count = 0
        self.run_count = 0
        self.recovered_event = threading.Event()
        self.active_resources = 0
        self.max_concurrent_resources = 0

    def setup_resource(self):
        self.setup_count += 1
        self.active_resources += 1
        self.max_concurrent_resources = max(self.max_concurrent_resources, self.active_resources)

    def teardown_resource(self):
        self.teardown_count += 1
        self.active_resources -= 1

    def run_service(self):
        self.run_count += 1
        if self.permanent:
            raise PermanentFault("fatal config error")
        if self.run_count <= self.fail_runs:
            raise RuntimeError("transient camera disconnect")
        self.recovered_event.set()
        self._stop_event.wait(timeout=5)


def test_temporary_crash_runs_teardown_before_retry():
    service = _FlakyService(fail_runs=1)
    service.start()
    try:
        assert service.recovered_event.wait(timeout=3)
        assert service.setup_count == 2
        assert service.teardown_count == 1
        assert service.max_concurrent_resources == 1
    finally:
        service.stop()

    assert service.teardown_count == 2
    assert service.active_resources == 0


def test_permanent_fault_clears_started_and_allows_restart():
    service = _FlakyService(permanent=True)
    service.start()
    assert service._thread is not None
    service._thread.join(timeout=3)

    assert not service.is_running()
    assert not service.is_started()
    assert service.setup_count == 1
    assert service.teardown_count == 1

    # Can be started again after permanent fault is resolved
    service.permanent = False
    service.fail_runs = 0
    service.start()
    try:
        assert service.recovered_event.wait(timeout=3)
        assert service.is_started()
    finally:
        service.stop()


def test_permanent_fault_before_start_returns_is_kept(monkeypatch):
    start_thread = threading.Thread.start

    def start_and_join(thread: threading.Thread):
        start_thread(thread)
        thread.join(timeout=3)  # the service fails before start() continues

    monkeypatch.setattr(threading.Thread, "start", start_and_join)
    service = _FlakyService(permanent=True)
    service.start()

    assert not service.is_started()


class _BlockedService(ResilientService):
    STOP_TIMEOUT = 0.2

    def __init__(self):
        super().__init__(retry_delay=0.02, max_backoff=0.1)
        self.setup_count = 0
        self.teardown_count = 0
        self.blocked_event = threading.Event()
        self.release_event = threading.Event()

    def setup_resource(self):
        self.setup_count += 1

    def teardown_resource(self):
        self.teardown_count += 1

    def run_service(self):
        self.blocked_event.set()
        self.release_event.wait(timeout=10)  # like a call into the hardware that ignores the stop event


def test_stop_returns_although_service_is_blocked():
    service = _BlockedService()
    service.start()
    assert service.blocked_event.wait(timeout=3)
    blocked_thread = service._thread
    assert blocked_thread is not None

    try:
        stopper = threading.Thread(target=service.stop, daemon=True)
        stopper.start()
        stopper.join(timeout=3)

        assert not stopper.is_alive()
        assert not service.is_started()

        # starting now would revive the blocked thread next to a new one
        service.start()
        assert not service.is_started()
        assert service._thread is blocked_thread
    finally:
        service.release_event.set()

    blocked_thread.join(timeout=3)
    assert not blocked_thread.is_alive()
    assert service.setup_count == 1
    assert service.teardown_count == 1

    # the blocked call returned, so the service can start again
    service.release_event.clear()
    service.blocked_event.clear()
    service.start()
    assert service.blocked_event.wait(timeout=3)
    assert service.setup_count == 2
    service.release_event.set()
    service.stop()


def test_recover_does_not_run_a_second_thread_next_to_a_blocked_one():
    service = _BlockedService()
    service.start()
    assert service.blocked_event.wait(timeout=3)
    blocked_thread = service._thread
    assert blocked_thread is not None

    try:
        service.recover()

        assert service._thread is blocked_thread
        assert not service.is_started()
    finally:
        service.release_event.set()

    blocked_thread.join(timeout=3)
    assert service.setup_count == 1


def test_crash_reporters_handle_exception_without_traceback():
    exc = RuntimeError("synthetic without traceback")
    assert exc.__traceback__ is None

    VerboseCrashReporter("test").report(exc)
    QuietCrashReporter("test").report(exc)
