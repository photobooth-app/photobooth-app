import asyncio
from asyncio import Queue
from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.sse import EventSourceResponse, ServerSentEvent

from ...container import container
from ...services.sse import sse_service
from ...services.sse.sse_ import (
    Client,
    SseEventDbClear,
    SseEventDbInsert,
    SseEventDbRemove,
    SseEventDbUpdate,
    SseEventIntervalInformationRecord,
    SseEventLogRecord,
    SseEventOnetimeInformationRecord,
    SseEventProcessStateinfo,
    SseEventTranslateableFrontendNotification,
)

router = APIRouter(tags=["home"])


SseEventModel = (
    SseEventTranslateableFrontendNotification
    | SseEventProcessStateinfo
    | SseEventDbInsert
    | SseEventDbUpdate
    | SseEventDbRemove
    | SseEventDbClear
    | SseEventLogRecord
    | SseEventOnetimeInformationRecord
    | SseEventIntervalInformationRecord
)  # used to include in the api doc for typescript-opentype generator use in client.


async def _subscribe_client(request: Request) -> AsyncIterator[Client]:
    # local message queue, each client has it's own queue
    # limit max queue size in case client doesnt catch up so fast.
    # if there are more than 100 messages in the queue
    # it can be assumed that the connection is broken or something.
    # Queue changed in python 3.10, for compatiblity subscribe is
    # async since queue reuses the async thread
    # that would not be avail if outer function of queue is sync.
    # https://docs.python.org/3.11/library/asyncio-queue.html
    queue: Queue[ServerSentEvent] = Queue(100)
    client: Client = Client(request, queue, asyncio.get_running_loop())
    sse_service.setup_client(client=client)

    # Keep registration scoped to the entire response, including disconnects.
    try:
        await asyncio.to_thread(container.information_service.initial_emit, client)
        await asyncio.to_thread(container.processing_service.initial_emit, client)
        yield client
    finally:
        sse_service.remove_client(client)


# Explicitly document the event payload models for the frontend DTO generator.
@router.get("/sse", response_class=EventSourceResponse, responses={200: {"model": SseEventModel}})
async def subscribe(client: Annotated[Client, Depends(_subscribe_client)]) -> AsyncIterator[ServerSentEvent]:
    """Eventstream to feed clients with server generated events and data."""
    async for event in sse_service.event_iterator(client=client):
        yield event
