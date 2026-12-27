import time
from functools import partial
from pathlib import Path, PureWindowsPath
from threading import Event
from typing import cast
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx2
import pytest

from photobooth.plugins.synchronizer.config import OndemandShareConfig, RemoteConfig, ShareConfig, SynchronizerConfig
from photobooth.plugins.synchronizer.immediate_synchronizer import ThreadedImmediateSyncPipeline
from photobooth.plugins.synchronizer.regular_synchronizer import ThreadedRegularSync
from photobooth.plugins.synchronizer.shareondemand import ShareOnDemandService
from photobooth.plugins.synchronizer.synchronizer import Synchronizer
from photobooth.plugins.synchronizer.types import CopyOperation, DeleteOperation, TaskDelete
from photobooth.utils.backoff import Backoff


@pytest.fixture(scope="function")
def sync():
    """Create a SynchronizerRclone with mocked config + mocked rclone client."""

    with (
        patch("photobooth.plugins.synchronizer.synchronizer.RcloneApi") as mock_rclone_ctor,
        patch("photobooth.plugins.synchronizer.synchronizer.ThreadedImmediateSyncPipeline") as mock_pipeline_ctor,
    ):
        mock_client = MagicMock()
        mock_pipeline = MagicMock()

        mock_rclone_ctor.return_value = mock_client
        mock_pipeline_ctor.return_value = mock_pipeline

        s = Synchronizer()

        cfg = SynchronizerConfig()
        cfg.common.enabled = True
        cfg.common.enabled_share_links = True
        cfg.common.enabled_custom_qr_url = True
        cfg.common.custom_qr_url = "http://test123"

        # Enable first remote for all sync types
        remote = cfg.remotes[0]
        remote.enabled = True
        remote.enable_regular_sync = True
        remote.enable_immediate_sync = True
        remote.enable_sharepage_sync = True
        remote.shareconfig.enabled = True
        remote.shareconfig.use_sharepage = False

        s._config = cfg

        s.start()
        s.wait_until_ready()
        # time.sleep(1)

        yield s

        s.stop()


# ---------------------------------------------------------------------------
# start() / stop()
# ---------------------------------------------------------------------------


def test_service_real():
    sr = Synchronizer()

    cfg = SynchronizerConfig()
    cfg.common.enabled = True

    sr._config = cfg

    sr.start()
    sr.wait_until_ready()

    sr.stop()


# ---------------------------------------------------------------------------
# get_share_links()
# ---------------------------------------------------------------------------


def test_get_share_links_public(sync: Synchronizer):

    sync._rclone_client.publiclink.return_value.link = "https://remote/link"  # type: ignore

    out = sync.get_share_links(Path("media/file.jpg"), uuid4(), revision=0)
    assert out == ["http://test123", "https://remote/link"]


def test_get_share_links_public_failure(sync):

    sync._rclone_client.publiclink.side_effect = Exception("boom")

    out = sync.get_share_links(Path("media/file.jpg"), uuid4(), revision=0)
    assert out == ["http://test123"]


def test_get_share_links_custom_url_includes_revision(sync: Synchronizer):
    identifier = uuid4()
    sync._config.common.custom_qr_url = "https://example/{identifier}/{filename}?revision={revision}"

    links = sync.get_share_links(Path("media/file.jpg"), identifier, revision=3)

    assert links[0] == f"https://example/{identifier}/file.jpg?revision=3"


def test_shareondemand_revision_changes_url_and_upload_id(tmp_path: Path):
    identifier = uuid4()
    service = ShareOnDemandService(MagicMock(), "", "", "https://example.test/share", "key")
    media_path = tmp_path / "image.jpg"
    media_path.write_bytes(b"image")
    service._mediacollection_db.get_item = MagicMock(return_value=MagicMock(processed=media_path))
    upload_id = f"{identifier}_3"

    previous_link = service.get_share_link(identifier, revision=2)
    link = service.get_share_link(identifier, revision=3)
    assert previous_link != link
    assert f"id%3D{identifier}%26rev%3D3" in link

    queue_response = MagicMock()
    queue_response.json.return_value = {"id": upload_id}

    def post(_url, *, data, **_kwargs):
        if data["action"] == "getpendingjob":
            return queue_response
        return MagicMock()

    with patch("photobooth.plugins.synchronizer.shareondemand.httpx2.post", side_effect=post):
        service._handle_next_job()

    service._mediacollection_db.get_item.assert_called_once_with(identifier)


def test_shareondemand_publishes_again_and_keeps_polling_after_an_error():
    rclone = MagicMock()
    service = ShareOnDemandService(rclone, "remote:", "sub", "https://example.test/share", "key")
    service.poll_every = 0.01
    polls: list[str] = []
    recovered = Event()

    def post(_url, *, data, **_kwargs):
        polls.append(data["action"])
        if len(polls) == 1:
            raise httpx2.ConnectError("network down")
        recovered.set()
        response = MagicMock()
        response.json.return_value = {"ping": True}
        return response

    module = "photobooth.plugins.synchronizer.shareondemand"
    with (
        patch(f"{module}.httpx2.post", side_effect=post),
        patch("photobooth.utils.resilientthread.Backoff", partial(Backoff, initial=0.01)),
        patch.object(service, "_is_online", return_value=True),
    ):
        service.start()
        try:
            assert recovered.wait(3)
        finally:
            service.stop()

    assert rclone.copyfile.call_count == 4  # api.php and index.html, twice


def test_shareondemand_default_apikey_entropy():
    cfg = OndemandShareConfig()
    assert len(cfg.apikey) == 32
    int(cfg.apikey, 16)


def test_shareondemand_copy_frontend_escapes_apikey_and_cleans_tempfile():
    uploaded_paths: list[Path] = []
    uploaded_api_php_content: list[str] = []

    def fake_copyfile(src_fs: str, src_remote: str, dst_fs: str, dst_remote: str):
        path = Path(src_fs) / src_remote
        if dst_remote.endswith("api.php"):
            uploaded_paths.append(path)
            uploaded_api_php_content.append(path.read_text(encoding="utf-8"))

    rclone = MagicMock()
    rclone.copyfile.side_effect = fake_copyfile
    apikey = "sec'ret\\$key123"
    service = ShareOnDemandService(rclone, "remote:", "sub", "https://example.test/share", apikey)

    service._copy_frontend_to_remote()

    assert len(uploaded_paths) == 1
    assert not uploaded_paths[0].exists()
    assert "const APIKEY = 'sec\\'ret\\\\$key123';" in uploaded_api_php_content[0]
    assert "hash_equals('changedefault!', $this->apiKey)" in uploaded_api_php_content[0]


def test_shareondemand_copy_frontend_cleans_tempfile_on_error():
    uploaded_paths: list[Path] = []

    def failing_copyfile(src_fs: str, src_remote: str, _dst_fs: str, _dst_remote: str):
        uploaded_paths.append(Path(src_fs) / src_remote)
        raise RuntimeError("upload failed")

    rclone = MagicMock()
    rclone.copyfile.side_effect = failing_copyfile
    service = ShareOnDemandService(rclone, "remote:", "sub", "https://example.test/share", "0123456789abcdef")

    with pytest.raises(RuntimeError, match="upload failed"):
        service._copy_frontend_to_remote()

    assert len(uploaded_paths) == 1
    assert not uploaded_paths[0].exists()


# ---------------------------------------------------------------------------
# get_stats()
# ---------------------------------------------------------------------------


def test_get_stats_ok(sync: Synchronizer):
    mock_client = sync._rclone_client

    mock_client.core_stats.return_value = MagicMock(  # type: ignore
        bytes=100,
        totalBytes=200,
        eta=10,
        errors=0,
        speed=1024 * 1024,
        totalTransfers=5,
        deletes=1,
        lastError="",
        transferring=[],
    )

    mock_client.job_list.return_value = MagicMock(runningIds=[5])  # type: ignore

    stats = sync.get_stats()

    assert stats is not None
    assert stats.name == "Synchronizer"


def test_get_stats_error(sync: Synchronizer):
    sync._rclone_client.core_stats.side_effect = Exception("fail")  # type: ignore

    stats = sync.get_stats()

    assert stats is not None
    assert stats.stats[0].name == "Error"


# ---------------------------------------------------------------------------
# _copy_sharepage_to_remotes()
# ---------------------------------------------------------------------------
def test_copy_sharepage_to_remotes(sync: Synchronizer):
    # Patch resources.files("web").joinpath("sharepage/index.html")
    with patch("photobooth.plugins.synchronizer.synchronizer.resources.files") as mock_files:
        # Make joinpath return a real file path (this test file)
        mock_files.return_value.joinpath.return_value = Path(__file__)
        r = sync._config.remotes[0]
        before_calls = sync._rclone_client.copyfile_async.call_count  # type: ignore
        sync._copy_sharepage_to_remotes(remote=r)
        assert sync._rclone_client.copyfile_async.call_count == before_calls + 1  # type: ignore


# ---------------------------------------------------------------------------
# collection_* hooks
# ---------------------------------------------------------------------------


def test_collection_hooks(sync: Synchronizer):
    with patch.object(sync._immediate_pipeline, "submit") as mock_put:
        f = Path("media/test.jpg")

        sync.collection_files_added([f], priority_modifier=0)
        sync.collection_files_updated([f])
        sync.collection_files_deleted([f])

        assert mock_put.call_count == 3


def test_immediateSnycPipeline_skip_delete_op_when_upload_only_is_enabled():
    remotes = [
        RemoteConfig(enabled=True, description="backup", name="backup:", subdir="archive", copy_only_mode=True, shareconfig=ShareConfig()),
        RemoteConfig(enabled=True, description="sync", name="sync:", subdir="archive", copy_only_mode=False, shareconfig=ShareConfig()),
    ]

    pipeline = ThreadedImmediateSyncPipeline(rclone=MagicMock(), remotes=remotes, max_concurrency=0)
    pipeline.submit(TaskDelete(Path("media/test.jpg")), priority=19)

    assert len(pipeline.results) == 1
    assert pipeline.queue.qsize() == 1

    queued_job = pipeline.queue.get_nowait()
    assert isinstance(queued_job.operation, DeleteOperation)
    assert queued_job.operation.dst_fs == "sync:"
    assert queued_job.operation.dst_remote == "archive/media/test.jpg"


def test_immediate_delete_waits_for_upload_to_same_destination():
    from photobooth.plugins.synchronizer.types import TaskCopy

    remote = RemoteConfig(enabled=True, name="sync:", subdir="", shareconfig=ShareConfig())
    rclone = MagicMock()
    pipeline = ThreadedImmediateSyncPipeline(rclone, [remote], max_concurrency=2)
    original = Path("media/camera_original/test.jpg")
    other = Path("media/processed_full/test.jpg")
    uploading, resume, other_deleted, original_deleted = Event(), Event(), Event(), Event()
    operations = []

    def upload(op):
        uploading.set()
        assert resume.wait(5)
        operations.append("uploaded")

    def delete(fs, path):
        if path == original.as_posix():
            operations.append("deleted")
            original_deleted.set()
        elif path == other.as_posix():
            other_deleted.set()

    rclone.deletefile.side_effect = delete
    with patch.object(pipeline, "_copyfile", side_effect=upload):
        try:
            pipeline.submit(TaskCopy(original))
            assert uploading.wait(5)
            pipeline.submit(TaskDelete(original), priority=19)
            pipeline.submit(TaskDelete(other), priority=20)
            assert other_deleted.wait(5)
            assert not original_deleted.is_set()
            resume.set()
            assert original_deleted.wait(5)
            assert operations == ["uploaded", "deleted"]
        finally:
            resume.set()
            pipeline.stop()


def test_regularSync_uses_copy_for_upload_only_remotes():
    remotes = [
        RemoteConfig(enabled=True, description="backup", name="backup:", subdir="archive", copy_only_mode=True, shareconfig=ShareConfig()),
        RemoteConfig(enabled=True, description="sync", name="sync:", subdir="archive", copy_only_mode=False, shareconfig=ShareConfig()),
    ]

    rclone = MagicMock()
    rclone.copy_async.return_value = MagicMock(jobid=11)
    rclone.sync_async.return_value = MagicMock(jobid=22)

    regular_sync = ThreadedRegularSync(rclone=rclone, fullsync_remotes=remotes, sync_interval_s=999)
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and rclone.job_list.call_count < 1:
            time.sleep(0.01)
    finally:
        regular_sync.stop()

    assert rclone.copy_async.call_count == 1
    assert rclone.sync_async.call_count == 1
    assert rclone.job_list.call_count == 1


def test_regular_sync_stop_aborts_running_jobs():
    remotes = [RemoteConfig(enabled=True, description="sync", name="sync:", subdir="archive", shareconfig=ShareConfig())]

    rclone = MagicMock()
    rclone.sync_async.return_value = MagicMock(jobid=42)
    rclone.copy_async.return_value = MagicMock(jobid=42)
    rclone.job_list.return_value = MagicMock(runningIds=[42])  # large transfer, never finishes during the test

    regular_sync = ThreadedRegularSync(rclone=rclone, fullsync_remotes=remotes, sync_interval_s=999, usb_drive_change_monitor=False)
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and rclone.job_list.call_count < 2:
        time.sleep(0.01)
    assert rclone.job_list.call_count >= 2, "worker is expected to wait while the job is running"

    regular_sync.stop(timeout=1)
    assert not regular_sync._worker.is_alive()
    rclone._post.assert_any_call("job/stop", {"jobid": 42}, timeout=2)


def test_stop_resets_state_and_disables_hooks(sync: Synchronizer):
    sync.stop()

    assert sync._rclone_client is None
    assert sync._regular_sync is None
    assert sync._immediate_pipeline is None
    assert sync._shareondemand is None
    assert sync.get_share_links(Path("media/file.jpg"), uuid4(), revision=0) == []
    assert sync.get_stats() is None

    # Collection hooks must be safe no-ops after stop
    sync.collection_files_added([Path("media/file.jpg")], priority_modifier=0)
    sync.collection_files_updated([Path("media/file.jpg")])
    sync.collection_files_deleted([Path("media/file.jpg")])


def test_get_share_links_skips_disabled_remote(sync: Synchronizer):
    sync._config.remotes[0].enabled = False
    sync._config.remotes[0].shareconfig.enabled = True
    sync._rclone_client.publiclink.return_value.link = "https://remote/link"  # type: ignore

    out = sync.get_share_links(Path("media/file.jpg"), uuid4(), revision=0)

    assert out == ["http://test123"]
    sync._rclone_client.publiclink.assert_not_called()  # type: ignore


def test_get_stats_uses_1024_mib_divisor(sync: Synchronizer):
    mock_client = sync._rclone_client
    active_transfer = MagicMock(name="file.jpg", percentage=50, speedAvg=2 * 1024 * 1024)
    active_transfer.name = "file.jpg"

    mock_client.core_stats.return_value = MagicMock(  # type: ignore
        bytes=1024 * 1024,
        totalBytes=2 * 1024 * 1024,
        eta=10,
        errors=0,
        speed=1024 * 1024,
        totalTransfers=1,
        deletes=0,
        lastError="",
        transferring=[active_transfer],
    )
    mock_client.job_list.return_value = MagicMock(runningIds=[])  # type: ignore

    from photobooth.models.genericstats import SubList

    stats = sync.get_stats()
    assert stats is not None
    core_sublist = stats.stats[0]
    assert isinstance(core_sublist, SubList)
    speed_stat = next(s for s in core_sublist.val if s.name == "speed")
    assert speed_stat.val == pytest.approx(1.0)
    transfer_sublist = next(s for s in stats.stats if s.name == "Transfer #0")
    assert isinstance(transfer_sublist, SubList)
    speed_avg_stat = next(s for s in transfer_sublist.val if s.name == "speedAvg")
    assert speed_avg_stat.val == pytest.approx(2.0)


def test_immediate_sync_passes_forward_slashes_to_rclone_on_windows():
    from photobooth.plugins.synchronizer.types import TaskCopy

    remotes = [RemoteConfig(enabled=True, description="usb", name="usb:", subdir="photos", shareconfig=ShareConfig())]
    pipeline = ThreadedImmediateSyncPipeline(rclone=MagicMock(), remotes=remotes, max_concurrency=0)

    # the file is a windows path also when the test runs on linux, so the helper resolving it against the media folder is replaced
    with patch("photobooth.plugins.synchronizer.immediate_synchronizer.get_corresponding_remote_file", return_value=Path("media/sub/test.jpg")):
        pipeline.submit(TaskCopy(cast(Path, PureWindowsPath("media\\sub\\test.jpg"))))

    op = pipeline.queue.get_nowait().operation
    assert isinstance(op, CopyOperation)
    assert op.src_remote == "media/sub/test.jpg"
    assert op.dst_remote == "photos/media/sub/test.jpg"


def test_immediate_sync_submit_nonblocking_and_worker_skips_unavailable():
    from rclone_api.exceptions import RcloneProcessException

    from photobooth.plugins.synchronizer.types import JobStatus, TaskCopy

    remotes = [
        RemoteConfig(enabled=True, description="usb", name="usb:", subdir="photos", shareconfig=ShareConfig()),
    ]
    rclone = MagicMock()
    rclone.ls.side_effect = RcloneProcessException("not found", input=None, status=404, path="operations/list")

    # submit() must not call rclone.ls synchronously
    pipeline_no_workers = ThreadedImmediateSyncPipeline(rclone=rclone, remotes=remotes, max_concurrency=0)
    pipeline_no_workers.submit(TaskCopy(Path("media/test.jpg")))
    rclone.ls.assert_not_called()

    # worker checks ls and skips unavailable remote without retrying
    pipeline = ThreadedImmediateSyncPipeline(rclone=rclone, remotes=remotes, max_concurrency=1, max_retries=3, retry_delay=0.01)
    try:
        pipeline.submit(TaskCopy(Path("media/test.jpg")))
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            if pipeline.get_stats().failed == 1:
                break
            time.sleep(0.01)

        assert pipeline.get_stats().failed == 1
        assert rclone.ls.call_count == 1
        rclone.copyfile_async.assert_not_called()
        assert pipeline.results[0].status == JobStatus.FAILED
        assert pipeline.results[0].attempts == 1
    finally:
        pipeline.stop()


def test_regular_sync_survives_exceptions_and_continues():
    remotes = [
        RemoteConfig(enabled=True, description="broken", name="broken:", subdir="a", copy_only_mode=True, shareconfig=ShareConfig()),
        RemoteConfig(enabled=True, description="healthy", name="healthy:", subdir="b", copy_only_mode=False, shareconfig=ShareConfig()),
    ]

    rclone = MagicMock()

    def ls_side_effect(name: str, _subdir: str):
        if name == "broken:":
            raise RuntimeError("transient connection error")
        return []

    rclone.ls.side_effect = ls_side_effect
    rclone.sync_async.return_value = MagicMock(jobid=42)
    rclone.job_list.side_effect = RuntimeError("wait timeout")

    regular_sync = ThreadedRegularSync(rclone=rclone, fullsync_remotes=remotes, sync_interval_s=999, usb_drive_change_monitor=False)
    try:
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and rclone.job_list.call_count < 1:
            time.sleep(0.01)

        assert rclone.sync_async.call_count == 1
        assert rclone.job_list.call_count == 1
        assert regular_sync._worker.is_alive()
    finally:
        regular_sync.stop()
        assert not regular_sync._worker.is_alive()


def test_immediate_history_preserves_totals(monkeypatch):
    remote = RemoteConfig(enabled=True, name="sync:", subdir="", copy_only_mode=False, shareconfig=ShareConfig())
    pipeline = ThreadedImmediateSyncPipeline(MagicMock(), [remote], max_concurrency=0)
    monkeypatch.setattr(pipeline, "HISTORY_LIMIT", 2)
    for i in range(5):
        pipeline.submit(TaskDelete(Path(f"media/{i}.jpg")))
    monkeypatch.setattr(pipeline._stop_event, "is_set", lambda: not pipeline._by_destination)
    pipeline._worker_loop()
    assert len(pipeline.results) == 2
    assert pipeline.get_stats().finished == 5
    pipeline.reset()
    assert pipeline.get_stats().total == 0
    assert not pipeline.results
