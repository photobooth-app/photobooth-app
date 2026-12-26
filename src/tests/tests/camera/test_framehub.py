import asyncio
from unittest.mock import Mock

import pytest

from photobooth.services.camera.driver import JpegPicture
from photobooth.services.camera.encoder import PreviewEncoder
from photobooth.services.camera.framehub import FrameHub
from photobooth.utils.exceptions import BackendNotRunning


@pytest.mark.asyncio
async def test_source_needs_no_jpeg_and_clients_share_work():
    encoder = Mock(spec=PreviewEncoder)
    hub = FrameHub(2, encoder, 6)
    picture = JpegPicture(b"raw", view=None, timestamp=3.0)
    hub.publish(picture)
    source = await hub.next_source(0, 0, 1)
    assert source.picture is picture and source.orientation == 6 and source.timestamp == 3.0
    encoder.offer.assert_not_called()

    first = asyncio.create_task(hub.next(0, 0, 1))
    other = asyncio.create_task(hub.next(1, 0, 1))
    await asyncio.sleep(0)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    hub.finish(source.seq, picture, b"jpeg")
    frame = await other
    assert frame.data == b"jpeg" and frame.seq == source.seq
    assert await hub.next(0, 0, 1) is frame
    encoder.offer.assert_called_once_with(picture, source.seq)


@pytest.mark.asyncio
async def test_slow_conversion_skips_intermediate_frames_and_reconnect_discards_old_result():
    encoder = Mock(spec=PreviewEncoder)
    hub = FrameHub(1, encoder, 1)
    first = JpegPicture(b"first")
    hub.publish(first)
    old = await hub.next_source(0, 0, 1)
    client = asyncio.create_task(hub.next(0, 0, 1))
    await asyncio.sleep(0)
    hub.publish(JpegPicture(b"second"))
    second = asyncio.create_task(hub.next(0, old.seq, 1))
    await asyncio.sleep(0)
    encoder.offer.assert_called_once()
    latest = JpegPicture(b"latest")
    hub.publish(latest)
    hub.finish(old.seq, first, b"first")
    assert (await client).data == b"first"
    await asyncio.sleep(0)
    seq = (await hub.next_source(0, old.seq, 1)).seq
    encoder.offer.assert_called_with(latest, seq)
    hub.clear()
    assert not hub.finish(seq, latest, b"stale")
    hub.close()
    with pytest.raises(BackendNotRunning):
        await second
