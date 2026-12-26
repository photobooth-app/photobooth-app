import asyncio
from concurrent.futures import Future
from unittest.mock import Mock

import pytest

from photobooth.services.camera.driver import JpegPicture, Picture
from photobooth.services.camera.encoder import PreviewEncoder
from photobooth.services.camera.framehub import FrameHub
from photobooth.utils.exceptions import BackendNotRunning


@pytest.fixture
def preview():
    """Let each test control exactly when the worker finishes a conversion."""
    jobs = asyncio.Queue[tuple[Picture, Future[bytes]]]()

    def encode(picture: Picture) -> Future[bytes]:
        result = Future[bytes]()
        jobs.put_nowait((picture, result))
        return result

    encoder = Mock(spec=PreviewEncoder)
    encoder.encode.side_effect = encode
    on_preview = Mock()
    return FrameHub(2, encoder, 6, on_preview), jobs, on_preview


@pytest.mark.asyncio
async def test_source_needs_no_jpeg_and_clients_share_work(preview):
    hub, jobs, on_preview = preview
    picture = JpegPicture(b"raw", view=None, timestamp=3.0)
    hub.publish(picture)
    source = await hub.next_source(0, 0, 1)
    assert source.picture is picture and source.orientation == 6 and source.timestamp == 3.0
    assert jobs.empty()

    first = asyncio.create_task(hub.next(0, 0, 1))
    other = asyncio.create_task(hub.next(1, 0, 1))
    raw, result = await asyncio.wait_for(jobs.get(), 1)
    assert raw is picture
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    result.set_result(b"jpeg")
    frame = await other
    assert frame.data == b"jpeg" and frame.seq == source.seq
    assert await hub.next(0, 0, 1) is frame
    assert jobs.empty()
    on_preview.assert_called_once_with(None, None)


@pytest.mark.asyncio
async def test_slow_conversion_skips_intermediate_frames_and_stop_wakes_clients(preview):
    hub, jobs, on_preview = preview
    first = JpegPicture(b"first")
    hub.publish(first)
    old = await hub.next_source(0, 0, 1)
    client = asyncio.create_task(hub.next(0, 0, 1))
    _, result = await asyncio.wait_for(jobs.get(), 1)
    hub.publish(JpegPicture(b"second"))
    second = asyncio.create_task(hub.next(0, old.seq, 1))
    await asyncio.sleep(0)
    latest = JpegPicture(b"latest")
    hub.publish(latest)
    result.set_result(b"first")
    assert (await client).data == b"first"
    picture, pending = await asyncio.wait_for(jobs.get(), 1)
    assert picture is latest
    hub.close()
    with pytest.raises(BackendNotRunning):
        await second
    assert pending.cancelled()
    on_preview.assert_called_once_with(0, None)


@pytest.mark.asyncio
async def test_reconnect_after_encoding_before_client_resumes(preview):
    hub, jobs, on_preview = preview
    fresh = JpegPicture(b"fresh")

    def reconnect():
        hub.clear()
        hub.publish(fresh)

    # Queue the reconnect just before the finished task wakes its waiters.
    def schedule_reconnect(view, error):
        on_preview.side_effect = None
        asyncio.get_running_loop().call_soon(reconnect)

    on_preview.side_effect = schedule_reconnect
    hub.publish(JpegPicture(b"old"))
    waiting = asyncio.create_task(hub.next(0, 0, 1))
    _, old = await asyncio.wait_for(jobs.get(), 1)
    old.set_result(b"old")
    picture, result = await asyncio.wait_for(jobs.get(), 1)
    assert picture is fresh
    result.set_result(b"fresh")
    assert (await waiting).data == b"fresh"


@pytest.mark.asyncio
async def test_reconnect_during_conversion_ignores_late_error(preview):
    hub, jobs, on_preview = preview
    hub.publish(JpegPicture(b"old"))
    waiting = asyncio.create_task(hub.next(0, 0, 1))
    _, old = await asyncio.wait_for(jobs.get(), 1)
    assert old.set_running_or_notify_cancel()
    hub.clear()
    hub.publish(JpegPicture(b"fresh"))
    old.set_exception(ValueError("old connection"))
    _, result = await asyncio.wait_for(jobs.get(), 1)
    result.set_result(b"fresh")
    assert (await waiting).data == b"fresh"
    on_preview.assert_called_once_with(0, None)
