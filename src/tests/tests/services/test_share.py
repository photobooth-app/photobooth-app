import logging
import subprocess
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from photobooth.appconfig import appconfig
from photobooth.container import Container, container
from photobooth.database.database import engine
from photobooth.database.models import Mediaitem, ShareLimits
from photobooth.services.config.groups.share import ShareConfigurationSet, ShareProcessing, ShareProcessingParameters
from photobooth.utils.exceptions import ShareCommandError, ShareParameterError, WrongMediaTypeError

logger = logging.getLogger(name=None)


@pytest.fixture(scope="function")
def _container() -> Generator[Container, None, None]:

    # Setup
    appconfig.share.sharing_enabled = True
    appconfig.share.actions.clear()
    appconfig.share.actions.append(
        ShareConfigurationSet(
            name="share_action_infin",
            handles_images_only=False,
            processing=ShareProcessing(share_command="echo {filename}", share_blocked_time=0, max_shares=0),
            id="Share000",
        )
    )
    appconfig.share.actions.append(
        ShareConfigurationSet(
            name="share_action_blocked_2",
            handles_images_only=False,
            processing=ShareProcessing(share_command="echo {filename}", share_blocked_time=2, max_shares=0),
            id="Share001",
        )
    )
    appconfig.share.actions.append(
        ShareConfigurationSet(
            name="share_action_max_2",
            handles_images_only=False,
            processing=ShareProcessing(share_command="echo {filename}", share_blocked_time=0, max_shares=2),
            id="Share002",
        )
    )
    appconfig.share.actions.append(
        ShareConfigurationSet(
            name="share_action_handles_images_only",
            handles_images_only=True,
            processing=ShareProcessing(share_command="echo {filename}", share_blocked_time=0, max_shares=0),
            id="Share003",
        )
    )
    container.share_service.limit_counter_reset_all()
    container.information_service.stats_counter_reset_all()

    container.reload()
    yield container
    container.stop()


def _backdate_last_share(action_id: str, seconds: float):
    """simulate the time passed since the last share without actually waiting"""
    with Session(engine) as session, session.begin():
        limits = session.get_one(ShareLimits, action_id)
        limits.last_used_at -= timedelta(seconds=seconds)


@patch("subprocess.run")
def test_print_service_disabled(mock_run, _container: Container):
    """test answer when disabled globally"""

    appconfig.share.sharing_enabled = False

    with pytest.raises(ConnectionRefusedError):
        _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[0].id)

    assert mock_run.assert_not_called


@patch("subprocess.run")
def test_print_image(mock_run, _container: Container):
    """enable service and try to print"""

    _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[0].id)

    # check subprocess.run was invoked
    mock_run.assert_called_once()
    stats = _container.information_service._gather_stats_counter()
    assert [(row.action_id, row.action_type, row.count) for row in stats] == [("Share000", "share", 1)]


@patch("subprocess.run")
def test_print_image_blocked(mock_run, _container: Container):
    """enable service and try to print, check that it repsonds blocking correctly"""

    # two prints issued
    _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[1].id)
    _backdate_last_share(appconfig.share.actions[1].id, 2.5)

    _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[1].id)
    _backdate_last_share(appconfig.share.actions[1].id, 1)
    with pytest.raises(BlockingIOError):
        _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[1].id)

    # check subprocess.run was invoked
    share_command_calls = [call for call in mock_run.call_args_list if call.args and call.args[0][0] == "echo"]
    assert len(share_command_calls) == 2
    assert _container.information_service._gather_stats_counter()[0].count == 2


@patch("subprocess.run")
def test_is_limited_exceeded(mock_run, _container: Container):
    """Test is_limited when max_shares is 0, meaning no limit."""
    test_action_index = 2
    # fake share used before.
    for _ in range(appconfig.share.actions[test_action_index].processing.max_shares):
        _container.share_service.record_successful_share(appconfig.share.actions[test_action_index].id)

    with pytest.raises(BlockingIOError):
        _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[test_action_index].id)

    # command was not called, means quota exceeded.
    assert mock_run.assert_not_called


@patch("subprocess.run")
def test_print_wrong_mediatype_raises(mock_run, _container: Container):
    """enable service and try to print, check that it repsonds blocking correctly"""

    # video fails for images only action
    with pytest.raises(WrongMediaTypeError):
        _container.share_service.share(Mediaitem(media_type="video", processed=Path("1.mp4")), appconfig.share.actions[3].id)
    # animation
    with pytest.raises(WrongMediaTypeError):
        _container.share_service.share(Mediaitem(media_type="animation", processed=Path("1.gif")), appconfig.share.actions[3].id)
    # multicamera
    with pytest.raises(WrongMediaTypeError):
        _container.share_service.share(Mediaitem(media_type="multicamera", processed=Path("1.gif")), appconfig.share.actions[3].id)

    # check subprocess.run was not invoked
    assert mock_run.call_count == 0

    # image
    _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[3].id)

    # collage
    _container.share_service.share(Mediaitem(media_type="collage", processed=Path("1.jpg")), appconfig.share.actions[3].id)

    # check subprocess.run was not invoked
    assert mock_run.call_count == 2


@patch("subprocess.run")
def test_share_parameters_are_literal_arguments_and_keep_defaults(mock_run, _container: Container, tmp_path: Path):
    action = appconfig.share.actions[0]
    action.processing.share_command = 'send-mail "{filename}" "{mail}" {copies}'
    action.processing.parameters = [
        ShareProcessingParameters(key="mail", ui_type="input", default="default@example.org", valid_min="1", valid_max="128"),
        ShareProcessingParameters(key="copies", default="1", valid_min="1", valid_max="3"),
    ]
    parameters = {"mail": 'guest@example.org"; touch /tmp/not-created; #'}
    filename = tmp_path / "photo with spaces.jpg"

    _container.share_service.share(Mediaitem(media_type="image", processed=filename), appconfig.share.actions[0].id, parameters)

    command = mock_run.call_args.args[0]
    assert command == [
        "send-mail",
        str(filename),
        parameters["mail"],
        "1",
    ]
    assert "shell" not in mock_run.call_args.kwargs
    assert parameters == {"mail": 'guest@example.org"; touch /tmp/not-created; #'}


@patch("subprocess.run")
def test_share_rejects_unconfigured_reserved_and_out_of_range_parameters(mock_run, _container: Container):
    action = appconfig.share.actions[0]
    action.processing.parameters = [
        ShareProcessingParameters(key="copies", default="1", valid_min="1", valid_max="3"),
        ShareProcessingParameters(key="mail", ui_type="input", default="test", valid_min="1", valid_max="128"),
    ]

    invalid_parameters: list[dict[str, str]] = [
        {"unknown": "value"},
        {"filename": "other.jpg"},
        {"copies": "4"},
        {"copies": "not-an-integer"},
        {"mail": "x" * 129},
    ]
    for parameters in invalid_parameters:
        with pytest.raises(ShareParameterError):
            _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[0].id, parameters)

    mock_run.assert_not_called()


@patch("subprocess.run")
def test_share_command_failure_does_not_increment_quota(mock_run, _container: Container):
    action = appconfig.share.actions[0]
    mock_run.side_effect = subprocess.CalledProcessError(1, ["echo"], stderr=b"private command output")

    with pytest.raises(ShareCommandError, match="Share command failed"):
        _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), appconfig.share.actions[0].id)

    with Session(engine) as session:
        assert session.get(ShareLimits, action.id) is None
    assert not _container.information_service._gather_stats_counter()


@pytest.mark.parametrize(
    "error",
    [
        subprocess.TimeoutExpired(["echo"], timeout=6),
        OSError("executable not found"),
    ],
)
@patch("photobooth.services.share.sse_service.dispatch_event")
@patch("subprocess.run")
def test_share_command_timeout_and_oserror_dispatch_failure_sse(mock_run, mock_dispatch, error, _container: Container):
    action = appconfig.share.actions[0]
    mock_run.side_effect = error

    with pytest.raises(ShareCommandError, match="Share command failed"):
        _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), action.id)

    dispatched_keys = [call.args[0].message_key for call in mock_dispatch.call_args_list if hasattr(call.args[0], "message_key")]
    assert "share.process_started" in dispatched_keys
    assert "share.process_failed" in dispatched_keys
    with Session(engine) as session:
        assert session.get(ShareLimits, action.id) is None


def test_limits_follow_id_after_rename_and_reorder(_container: Container):
    action = appconfig.share.actions[0]
    _container.share_service.record_successful_share(action.id)
    action.name = "Renamed"
    appconfig.share.actions.reverse()
    counters = _container.information_service.get_interval_inforecord().limits_counter
    assert [(entry.action_id, entry.action, entry.count) for entry in counters] == [(action.id, "Renamed", 1)]
    _container.share_service.limit_counter_reset(action.id)
    assert not _container.information_service.get_interval_inforecord().limits_counter
    info = _container.information_service
    assert [(row.action_id, row.action, row.count) for row in info._gather_stats_counter()] == [(action.id, "Renamed", 1)]
    _container.share_service.record_successful_share(action.id)
    other = appconfig.share.actions[0]
    other.name = action.name
    _container.share_service.record_successful_share(other.id)
    assert {row.action_id: row.count for row in info._gather_stats_counter()} == {action.id: 2, other.id: 1}
    info.stats_counter_reset(other.id)
    appconfig.share.actions.remove(action)
    assert [(row.action_id, row.action_type, row.action, row.count) for row in info._gather_stats_counter()] == [(action.id, "share", action.id, 2)]
    assert len(info._gather_limits_counter()) == 2


def test_concurrent_share_quota(_container: Container):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    action = appconfig.share.actions[0]
    action.processing.max_shares = 1
    ready = Barrier(2)

    def share():
        ready.wait(timeout=5)
        try:
            _container.share_service.share(Mediaitem(media_type="image", processed=Path("1.jpg")), action.id)
        except BlockingIOError:
            return False
        return True

    with (
        patch("photobooth.services.share.subprocess.run", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as command,
        ThreadPoolExecutor(max_workers=2) as pool,
    ):
        results = [pool.submit(share) for _ in range(2)]
        assert sorted(f.result(timeout=10) for f in results) == [False, True]
        command.assert_called_once()


def test_sqlite_wal_and_utc_timestamps(_container: Container):
    from datetime import UTC

    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert conn.exec_driver_sql("PRAGMA busy_timeout").scalar() == 5000

    action = appconfig.share.actions[0]
    _container.share_service.record_successful_share(action.id)
    with Session(engine) as session:
        row = session.get(ShareLimits, action.id)
        assert row is not None
        assert row.last_used_at.tzinfo == UTC
        assert _container.share_service.remaining_time_blocked(60, row.last_used_at) > 50
