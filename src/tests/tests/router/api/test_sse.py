import asyncio
import json
import logging
import subprocess
import sys
from functools import partial
from uuid import UUID

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from photobooth.appconfig import appconfig
from photobooth.application import app
from photobooth.container import container
from photobooth.services.sse import sse_service
from photobooth.services.sse.sse_ import Client, SseEventProcessStateinfo, SseService

logger = logging.getLogger(name=None)


def test_sse_stream1(client: TestClient, monkeypatch: pytest.MonkeyPatch):
    # TestClient buffers the stream until it ends, so bound the iterator just
    # for this test and shorten FastAPI's idle keepalive interval.
    monkeypatch.setattr(sse_service, "event_iterator", partial(sse_service.event_iterator, timeout=1.0))
    monkeypatch.setattr("fastapi.routing._PING_INTERVAL", 0.1)

    processstateinfo_counter = 0
    logrecord_counter = 0
    onetimeinformationrecord_counter = 0
    intervalinformationrecord_counter = 0
    ping_counter = 0

    # start a job so there will be some Process StateInfo
    container.processing_service.trigger_action(appconfig.actions.image[0].id)

    with client.stream("GET", "/sse") as response:
        assert response.headers["content-type"].startswith("text/event-stream")
        assert response.headers["cache-control"] == "no-cache"
        assert response.headers["x-accel-buffering"] == "no"
        for line in response.iter_lines():
            if line == ": ping":
                ping_counter += 1
            if line.startswith("data:"):
                assert isinstance(json.loads(line[len("data:") :]), dict)
            if line.startswith("id:"):
                UUID(line[len("id:") :].strip())
            if line.startswith("retry:"):
                assert line[len("retry:") :].strip() == "2000"
            if line.startswith("event:"):
                event = line[len("event:") :].lstrip()

                if event == "ProcessStateinfo":
                    processstateinfo_counter += 1
                if event == "LogRecord":
                    logrecord_counter += 1
                if event == "OnetimeInformationRecord":
                    onetimeinformationrecord_counter += 1
                if event == "IntervalInformationRecord":
                    intervalinformationrecord_counter += 1
                assert event != "ping"

    logger.info(
        f"seen {processstateinfo_counter} processstateinfos, {logrecord_counter} logrecords, "
        f"{intervalinformationrecord_counter} interval-informations {onetimeinformationrecord_counter} onetime-informations and {ping_counter} pings"
    )

    assert processstateinfo_counter > 0
    assert logrecord_counter > 0
    assert onetimeinformationrecord_counter > 0
    assert intervalinformationrecord_counter > 0
    assert ping_counter > 0
    assert not sse_service._clients


@pytest.mark.asyncio
async def test_sse_disconnect_and_reconnect(monkeypatch: pytest.MonkeyPatch):
    # Exercise an actual ASGI disconnect while the streaming response is open.
    monkeypatch.setattr("fastapi.routing._PING_INTERVAL", 0.05)
    monkeypatch.setattr(container.information_service, "initial_emit", lambda client=None: None)
    monkeypatch.setattr(container.processing_service, "_workflow_jobmodel", None)

    async def connect_and_disconnect():
        disconnect = asyncio.Event()
        chunks = []

        async def receive():
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            if message["type"] == "http.response.start":
                headers = dict(message["headers"])
                assert headers[b"content-type"].startswith(b"text/event-stream")
                assert headers[b"cache-control"] == b"no-cache"
                assert headers[b"x-accel-buffering"] == b"no"
            if message["type"] == "http.response.body":
                if b"event: ProcessStateinfo" in message["body"]:
                    chunks.append(message["body"])
                if message["body"] == b": ping\n\n":
                    assert len(sse_service._clients) == 1
                    disconnect.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/sse",
            "query_string": b"",
            "headers": [],
        }
        await asyncio.wait_for(app(scope, receive, send), timeout=3)

        assert chunks and b"data: {}\n" in chunks[0]
        assert b"retry: 2000\n" in chunks[0]
        assert not sse_service._clients

    await connect_and_disconnect()
    await connect_and_disconnect()


@pytest.mark.asyncio
async def test_sse_shutdown():
    service = SseService()
    subscription = Client(Request({"type": "http"}), asyncio.Queue())
    iterator = service.event_iterator(subscription)
    pending_event = asyncio.ensure_future(anext(iterator))
    await asyncio.sleep(0)
    service.request_shutdown()
    with pytest.raises(StopAsyncIteration):
        await asyncio.wait_for(pending_event, timeout=1)


def test_sse_openapi_models():
    schema = app.openapi()
    response = schema["paths"]["/api/sse"]["get"]["responses"]["200"]["content"]["text/event-stream"]
    models = [model["$ref"].split("/")[-1] for model in response["schema"]["anyOf"]]
    assert len(models) == 8
    assert all(model in schema["components"]["schemas"] for model in models)
    # DbInsert, DbUpdate and DbRemove transmit the bare item, so the item is documented instead of the event classes.
    assert "MediaitemPublic" in models
    assert not {"SseEventDbInsert", "SseEventDbUpdate", "SseEventDbRemove"} & set(models)


def test_sse_module_importable_standalone():
    result = subprocess.run(
        [sys.executable, "-c", "import photobooth.services.sse.sse_"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.asyncio
async def test_sse_dispatch_targets_single_client_and_is_threadsafe():
    service = SseService()
    loop = asyncio.get_running_loop()
    existing = Client(Request({"type": "http"}), asyncio.Queue(), loop)
    joining = Client(Request({"type": "http"}), asyncio.Queue(), loop)
    service.setup_client(existing)
    service.setup_client(joining)

    event = SseEventProcessStateinfo(source=None, target=None, jobmodel=None)
    await asyncio.to_thread(service.dispatch_event, event, joining)
    await asyncio.sleep(0)

    assert existing.queue.empty()
    received = joining.queue.get_nowait()
    assert received.event == "ProcessStateinfo"
    assert received.raw_data == "{}"


@pytest.mark.asyncio
async def test_sse_initial_emit_does_not_broadcast_to_existing_clients():
    loop = asyncio.get_running_loop()
    existing = Client(Request({"type": "http"}), asyncio.Queue(), loop)
    joining = Client(Request({"type": "http"}), asyncio.Queue(), loop)
    sse_service.setup_client(existing)
    sse_service.setup_client(joining)
    try:
        await asyncio.to_thread(container.information_service.initial_emit, joining)
        await asyncio.sleep(0)

        existing_events = []
        while not existing.queue.empty():
            existing_events.append(existing.queue.get_nowait().event)
        joining_events = []
        while not joining.queue.empty():
            joining_events.append(joining.queue.get_nowait().event)

        assert "OnetimeInformationRecord" not in existing_events
        assert "IntervalInformationRecord" not in existing_events
        assert "OnetimeInformationRecord" in joining_events
        assert "IntervalInformationRecord" in joining_events
    finally:
        sse_service.remove_client(joining)
        sse_service.remove_client(existing)
