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


def test_crash_reporters_handle_exception_without_traceback():
    exc = RuntimeError("synthetic without traceback")
    assert exc.__traceback__ is None

    VerboseCrashReporter("test").report(exc)
    QuietCrashReporter("test").report(exc)
