import asyncio
from unittest.mock import MagicMock

import pytest
from fastapi import Request

from photobooth.container import container
from photobooth.services import information as information_module
from photobooth.services.sse import sse_service
from photobooth.services.sse.sse_ import Client


def test_cpu_percent_thread_ends_on_quick_restart():
    service = information_module.InformationService(MagicMock())
    service.start()
    first_thread = service._cpu_percent_thread
    try:
        service.stop()
        service.start()

        first_thread.join(timeout=1)
        assert not first_thread.is_alive()
        assert service._cpu_percent_thread.is_alive()
    finally:
        service.stop()


# the two tests of the timer callback use a service of their own: the one of the container may have been started by an earlier
# test, and then its timer calls the callback as well.


def test_interval_timer_skips_when_no_sse_clients(monkeypatch: pytest.MonkeyPatch):
    service = information_module.InformationService(MagicMock())
    gather_mock = MagicMock()
    monkeypatch.setattr(service, "get_interval_inforecord", gather_mock)
    monkeypatch.setattr(sse_service, "has_clients", lambda: False)

    service._on_stats_interval_timer()

    gather_mock.assert_not_called()


def test_interval_timer_emits_when_sse_clients_connected(monkeypatch: pytest.MonkeyPatch):
    service = information_module.InformationService(MagicMock())
    sentinel = object()
    gather_mock = MagicMock(return_value=sentinel)
    dispatch_mock = MagicMock()
    monkeypatch.setattr(service, "get_interval_inforecord", gather_mock)

    client = Client(Request({"type": "http"}), asyncio.Queue())
    sse_service.setup_client(client)
    try:
        monkeypatch.setattr(sse_service, "dispatch_event", dispatch_mock)
        service._on_stats_interval_timer()
    finally:
        monkeypatch.undo()
        sse_service.remove_client(client)

    gather_mock.assert_called_once()
    dispatch_mock.assert_any_call(sentinel)


def test_mediacollection_file_counts_are_cached_and_invalidated(monkeypatch: pytest.MonkeyPatch):
    info = container.information_service
    info._cached_file_counts = None
    info._cached_file_counts_at = 0.0
    info._cached_db_counts = None

    now = [100.0]
    monkeypatch.setattr(information_module.time, "monotonic", lambda: now[0])

    counts = [{"files_media": 1, "files_cache": 2, "files_tmp": 3, "files_recycle": 4}]
    count_mock = MagicMock(side_effect=lambda: dict(counts[0]))
    monkeypatch.setattr(info, "_count_media_files", count_mock)

    first = info._gather_mediacollection()
    assert first["files_media"] == 1
    assert count_mock.call_count == 1

    # Within MEDIA_FILE_COUNT_INTERVAL and unchanged DB counts -> cached result reused
    now[0] += information_module.MEDIA_FILE_COUNT_INTERVAL - 1.0
    counts[0] = {"files_media": 99, "files_cache": 99, "files_tmp": 99, "files_recycle": 99}
    second = info._gather_mediacollection()
    assert second["files_media"] == 1
    assert count_mock.call_count == 1

    # After MEDIA_FILE_COUNT_INTERVAL elapses -> recounts files
    now[0] += 2.0
    third = info._gather_mediacollection()
    assert third["files_media"] == 99
    assert count_mock.call_count == 2

    # When DB counts change -> invalidates immediately even within interval
    info._cached_db_counts = (-1, -1)
    counts[0] = {"files_media": 42, "files_cache": 2, "files_tmp": 3, "files_recycle": 4}
    fourth = info._gather_mediacollection()
    assert fourth["files_media"] == 42
    assert count_mock.call_count == 3
