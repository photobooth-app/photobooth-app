import logging
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy.orm.attributes import flag_modified

from photobooth.database.models import Mediaitem
from photobooth.services.collection import MediacollectionService
from tests import ASSETS_PATH
from tests.tests.util import dummy_mediaitem

logger = logging.getLogger(name=None)


@pytest.fixture()
def cs():
    # setup
    cs = MediacollectionService()

    yield cs


def test_start_maintain(cs: MediacollectionService):
    with patch.object(cs, "on_start_maintain") as mock:
        cs.start()

        mock.assert_called()


def test_start_stop(cs: MediacollectionService):
    cs.start()
    cs.stop()
    cs.stop()


def test_maintain(cs: MediacollectionService):
    cs.on_start_maintain()


def test_add_item(cs: MediacollectionService):
    count_before = cs.count()

    cs.add_item(dummy_mediaitem())

    assert count_before + 1 == cs.count()


def test_add_item_filedoesntexist(cs: MediacollectionService):
    count_before = cs.count()

    with pytest.raises(FileNotFoundError):
        cs.add_item(
            Mediaitem(
                job_identifier=uuid4(),
                media_type="image",
                processed=ASSETS_PATH / "input_nonexistant.jpg",
                pipeline_config={},
                show_in_gallery=True,
            )
        )

    assert count_before == cs.count()


def test_get_item_latest_skips_hidden_items(cs: MediacollectionService):
    visible = dummy_mediaitem()
    hidden = dummy_mediaitem()
    hidden.show_in_gallery = False
    cs.add_item(visible)
    cs.add_item(hidden)

    assert cs.get_item_latest().id == visible.id


def test_update_item_increments_revision(cs: MediacollectionService):
    dummy_item = dummy_mediaitem()
    cs.add_item(dummy_item)
    revision_before_update = dummy_item.revision

    # "simulate" a change, so the item is updated actually in the db.
    flag_modified(dummy_item, "pipeline_config")

    cs.update_item(dummy_item)

    assert dummy_item.revision > revision_before_update


def test_update_item_nochange_not_increment_revision(cs: MediacollectionService):
    dummy_item = dummy_mediaitem()
    cs.add_item(dummy_item)
    revision_before_update = dummy_item.revision

    cs.update_item(dummy_item)

    assert dummy_item.revision == revision_before_update


@pytest.mark.parametrize("with_original", [True, False])
def test_delete_item(cs: MediacollectionService, with_original: bool):
    dummy_item = dummy_mediaitem()
    if not with_original:
        assert dummy_item.captured_original
        dummy_item.captured_original.unlink()
        dummy_item.captured_original = None
    cs.add_item(dummy_item)
    count_before = cs.count()

    with patch("photobooth.services.collection.pluggy_pm.hook.collection_files_deleted") as deleted:
        cs.delete_item(dummy_item)

    expected = [dummy_item.processed]
    if with_original:
        expected.append(dummy_item.captured_original)
    deleted.assert_called_once_with(files=expected)
    assert count_before - 1 == cs.count()


def test_delete_item_removes_cached_rows_and_files(cs: MediacollectionService):
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from photobooth.database.database import engine
    from photobooth.database.models import Cacheditem

    item = dummy_mediaitem()
    cs.add_item(item)
    cached = cs.cache.get_cached_repr(item, "thumbnail", processed=True)
    assert cached.filepath.is_file()

    cs.delete_item(item)

    assert not cached.filepath.exists()
    with Session(engine) as session:
        remaining = session.scalars(select(Cacheditem).where(Cacheditem.mediaitem_id == item.id)).all()
        assert remaining == []


def test_cached_item_does_not_wait_for_another_one_being_generated(cs: MediacollectionService):
    item = dummy_mediaitem()
    cs.add_item(item)
    cached = cs.cache.get_cached_repr(item, "thumbnail", processed=True)

    # the lock is released first if the test fails, so the worker can finish and the pool can shut down
    with ThreadPoolExecutor(max_workers=1) as pool, cs.cache._lock_cache_check:  # held while generating
        again = pool.submit(cs.cache.get_cached_repr, item, "thumbnail", True).result(timeout=5)

    assert again.id == cached.id


def test_on_start_maintain_removes_orphaned_cached_items(cs: MediacollectionService):
    from sqlalchemy.orm import Session

    from photobooth import CACHE_PATH
    from photobooth.database.database import engine
    from photobooth.database.models import Cacheditem

    orphan_id = uuid4()
    orphan_path = Path(CACHE_PATH, f"{orphan_id.hex}_orphan_test.jpg")
    orphan_path.write_bytes(b"orphan")

    orphan = Cacheditem(
        id=orphan_id,
        mediaitem_id=uuid4(),
        dimension="thumbnail",
        processed=False,
        revision=0,
        filepath=orphan_path,
    )
    with Session(engine) as session:
        session.add(orphan)
        session.commit()

    cs.on_start_maintain()

    assert not orphan_path.exists()
    with Session(engine) as session:
        assert session.get(Cacheditem, orphan_id) is None


def test_clear_all_notifies_plugins_and_sse_and_preserves_tmp(cs: MediacollectionService):
    from photobooth import TMP_PATH

    item = dummy_mediaitem()
    cs.add_item(item)
    cs.add_item(dummy_mediaitem())
    tmp_sentinel = Path(TMP_PATH, f"keep_me_{uuid4().hex}.tmp")
    tmp_sentinel.write_bytes(b"in-flight")

    try:
        with (
            patch("photobooth.services.collection.pluggy_pm.hook.collection_files_deleted") as mock_hook,
            patch("photobooth.services.collection.sse_service.dispatch_event") as mock_sse,
        ):
            cs.clear_all()

        assert tmp_sentinel.is_file()
        mock_hook.assert_called_once()
        files = mock_hook.call_args.kwargs["files"]
        assert item.processed in files
        assert item.captured_original in files
        assert None not in files
        # a single event regardless of the number of items, otherwise the clients' queues overflow
        db_events = [call.args[0].event for call in mock_sse.call_args_list if call.args[0].event.startswith("Db")]
        assert db_events == ["DbClear"]
    finally:
        tmp_sentinel.unlink(missing_ok=True)


def test_delete_item_missing_captured_original_cleans_up_processed_and_notifies(cs: MediacollectionService, monkeypatch: pytest.MonkeyPatch):
    from photobooth.appconfig import appconfig
    from photobooth.services.sse.sse_ import SseEventDbRemove

    item = dummy_mediaitem()
    cs.add_item(item)
    assert item.captured_original is not None
    item.captured_original.unlink()
    assert item.processed.is_file()

    monkeypatch.setattr(appconfig.common, "users_delete_to_recycle_dir", True)
    with (
        patch("photobooth.services.collection.pluggy_pm.hook.collection_files_deleted") as mock_hook,
        patch("photobooth.services.collection.sse_service.dispatch_event") as mock_sse,
    ):
        cs.delete_item(item)

    assert not item.processed.exists()
    with pytest.raises(FileNotFoundError):
        cs.get_item(item.id)
    mock_hook.assert_called_once()
    removed_ids = [call.args[0].mediaitem.id for call in mock_sse.call_args_list if isinstance(call.args[0], SseEventDbRemove)]
    assert item.id in removed_ids


def test_delete_item_moves_to_recycle_across_filesystems(cs: MediacollectionService, monkeypatch: pytest.MonkeyPatch):
    import errno
    import os

    from photobooth import RECYCLE_PATH
    from photobooth.appconfig import appconfig

    item = dummy_mediaitem()
    cs.add_item(item)
    assert item.captured_original is not None
    expected_bytes = item.captured_original.read_bytes()
    recycled_path = Path(RECYCLE_PATH, item.captured_original.name)

    def raise_exdev(src, dst):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    monkeypatch.setattr(appconfig.common, "users_delete_to_recycle_dir", True)
    monkeypatch.setattr(os, "rename", raise_exdev)
    try:
        cs.delete_item(item)

        assert not item.captured_original.exists()
        assert not item.processed.exists()
        assert recycled_path.is_file()
        assert recycled_path.read_bytes() == expected_bytes
    finally:
        recycled_path.unlink(missing_ok=True)
