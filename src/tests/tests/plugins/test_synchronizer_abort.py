"""Stopping during a transfer must not leave incomplete files on the remote. Uses the real rclone, also to serve the remotes."""

import socket
import subprocess
import time
from collections.abc import Generator
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from rclone_api import BINARY_PATH
from rclone_api.api import RcloneApi

from photobooth.plugins.synchronizer import regular_synchronizer
from photobooth.plugins.synchronizer.config import RemoteConfig, ShareConfig
from photobooth.plugins.synchronizer.immediate_synchronizer import ThreadedImmediateSyncPipeline
from photobooth.plugins.synchronizer.regular_synchronizer import ThreadedRegularSync
from photobooth.plugins.synchronizer.synchronizer import Synchronizer
from photobooth.plugins.synchronizer.transfers import remove_incomplete_file
from photobooth.plugins.synchronizer.types import JobStatus, TaskCopy

FILE_SIZE = 20_000_000


def _files(path: Path) -> dict[str, int]:
    return {p.relative_to(path).as_posix(): p.stat().st_size for p in path.rglob("*") if p.is_file()}


def _wait_until(condition, timeout: float = 8):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timeout waiting for condition"
        time.sleep(0.02)


@pytest.fixture(params=["local", "sftp", "webdav"])
def remote(request, tmp_path: Path) -> Generator[tuple[str, Path], None, None]:
    """rclone remote name and the folder where the remote stores its files"""
    target = tmp_path / "remote"
    target.mkdir()

    if request.param == "local":
        yield f"{target.as_posix()}/", target
        return

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    if request.param == "sftp":
        args = ["--user", "u", "--pass", "p"]
        obscured = subprocess.run([BINARY_PATH, "obscure", "p"], capture_output=True, text=True, check=True).stdout.strip()
        name = f":sftp,host=127.0.0.1,port={port},user=u,pass={obscured},shell_type=none:"
    else:
        args = []
        name = f":webdav,url='http://127.0.0.1:{port}':"

    server = subprocess.Popen([BINARY_PATH, "serve", request.param, str(target), f"--addr=127.0.0.1:{port}", *args], stderr=subprocess.DEVNULL)
    try:

        def listening():
            with socket.socket() as s:
                return s.connect_ex(("127.0.0.1", port)) == 0

        _wait_until(listening)
        yield name, target
    finally:
        server.kill()
        server.wait()


@pytest.fixture()
def synchronizer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Synchronizer, None, None]:
    """synchronizer with bandwidth limited rclone, so transfers can be aborted"""
    (tmp_path / "media").mkdir()
    (tmp_path / "media/video.mp4").write_bytes(b"N" * FILE_SIZE)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(regular_synchronizer, "MEDIA_PATH", "./media/")
    # on macOS rclone clones local files instead of copying them, which ignores the bandwidth limit
    monkeypatch.setenv("RCLONE_LOCAL_NO_CLONE", "true")

    s = Synchronizer()
    s._rclone_client = RcloneApi(bwlimit="2M", config_file=tmp_path / "rclone.conf")
    s._rclone_client.start()
    yield s
    s.stop()


@pytest.mark.parametrize("sync_type", ["immediate", "regular"])
def test_stop_leaves_no_incomplete_file(synchronizer: Synchronizer, remote: tuple[str, Path], sync_type: str):
    name, target = remote
    remotes = [RemoteConfig(enabled=True, name=name, subdir="", shareconfig=ShareConfig())]
    rclone = synchronizer._rclone_client
    assert rclone

    if sync_type == "immediate":
        synchronizer._immediate_pipeline = ThreadedImmediateSyncPipeline(rclone=rclone, remotes=remotes)
        synchronizer._immediate_pipeline.submit(TaskCopy(Path("media/video.mp4")))
    else:
        synchronizer._regular_sync = ThreadedRegularSync(rclone=rclone, fullsync_remotes=remotes, sync_interval_s=999, usb_drive_change_monitor=False)

    _wait_until(lambda: any(0 < size < FILE_SIZE for size in _files(target).values()))

    started = time.monotonic()
    synchronizer.stop()

    assert time.monotonic() - started < 5
    assert _files(target) == {}


def test_immediate_delete_preserves_copy_only_backup(tmp_path: Path, synchronizer: Synchronizer):
    assert synchronizer._rclone_client
    mirror, backup = tmp_path / "mirror", tmp_path / "backup"
    remotes = []
    for target in (mirror, backup):
        target.mkdir()
        remotes.append(
            RemoteConfig(enabled=True, name=f"{target.as_posix()}/", subdir="", copy_only_mode=target == backup, shareconfig=ShareConfig())
        )

    pipeline = ThreadedImmediateSyncPipeline(synchronizer._rclone_client, remotes)
    synchronizer._immediate_pipeline = pipeline
    files = [Path("media/camera_original/photo.jpg"), Path("media/processed_full/photo.jpg")]
    for file in files:
        file.parent.mkdir()
        file.write_bytes(b"image")
    synchronizer.collection_files_added(files, priority_modifier=0)
    _wait_until(lambda: pipeline.get_stats().finished == 4)
    expected = {file.as_posix(): 5 for file in files}
    assert _files(mirror) == _files(backup) == expected

    for file in files:
        file.unlink()
    synchronizer.collection_files_deleted(files)
    _wait_until(lambda: pipeline.get_stats().finished == 6)
    assert _files(mirror) == {}
    assert _files(backup) == expected


def test_immediate_copies_completely_and_reports_failure(tmp_path: Path, synchronizer: Synchronizer):
    assert synchronizer._rclone_client
    target = tmp_path / "remote"
    target.mkdir()
    (tmp_path / "media/image.jpg").write_bytes(b"image")
    remotes = [RemoteConfig(enabled=True, name=f"{target.as_posix()}/", subdir="", shareconfig=ShareConfig())]
    pipeline = ThreadedImmediateSyncPipeline(rclone=synchronizer._rclone_client, remotes=remotes, max_retries=1, retry_delay=0)
    synchronizer._immediate_pipeline = pipeline

    pipeline.submit(TaskCopy(Path("media/image.jpg")))
    _wait_until(lambda: pipeline.get_stats().finished == 1)
    assert _files(target) == {"media/image.jpg": 5}

    (target / "media/blocked.jpg").mkdir()  # rclone cannot replace a directory by the file
    (tmp_path / "media/blocked.jpg").write_bytes(b"image")
    pipeline.submit(TaskCopy(Path("media/blocked.jpg")))
    _wait_until(lambda: pipeline.get_stats().failed == 1)
    assert pipeline.results[1].status == JobStatus.FAILED


@pytest.mark.parametrize(
    ("fs_description", "size", "removed"),
    [("webdav root ''", 5, True), ("webdav root ''", 10, False), ("webdav root ''", None, False), ("S3 bucket x", 5, False)],
)
def test_remove_incomplete_file(fs_description: str, size: int | None, removed: bool):
    rclone = MagicMock()
    rclone._post.side_effect = lambda endpoint, *_args, **_kwargs: (
        {"String": fs_description} if endpoint == "operations/fsinfo" else {"item": None if size is None else {"Size": size}}
    )

    remove_incomplete_file(rclone, "remote:", "media/x.jpg", 10)

    assert ("operations/deletefile" in [call.args[0] for call in rclone._post.call_args_list]) is removed
