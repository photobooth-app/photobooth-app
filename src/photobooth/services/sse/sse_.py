import asyncio
import json
import logging
import threading
import time
import uuid
from abc import abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import Request
from fastapi.sse import ServerSentEvent
from pydantic import BaseModel

from ...database.schemas import MediaitemPublic, ShareLimitsPublic, UsageStatsPublic
from ...models.genericstats import GenericStats
from ..processor.models import UiJobModel

logger = logging.getLogger(__name__)


class SseEventBase(BaseModel):
    """basic class for sse events"""

    @property
    @abstractmethod
    def event(self) -> str:
        pass

    @property
    @abstractmethod
    def data(self) -> str:
        pass


class SseEventTranslateableFrontendNotification(SseEventBase):
    """some visible message in frontend"""

    message_key: str = ""
    context_data: dict[str, str] = field(default_factory=dict)
    color: str | None = None  # could a color or "positive", "negative", "warning", "info" or None, the UI default
    icon: str | None = None  # could a quasar icon or None, the UI default
    spinner: bool | None = None  # could be True or False, None same as False

    @property
    def event(self) -> str:
        return "TranslateableFrontendNotification"

    @property
    def data(self) -> str:
        return self.model_dump_json()


class SseEventProcessStateinfo(SseEventBase):
    """_summary_"""

    source: str | None
    target: str | None
    jobmodel: UiJobModel | None

    @property
    def event(self) -> str:
        return "ProcessStateinfo"

    @property
    def data(self) -> str:
        # either have it all or nothing
        if self.jobmodel and self.source and self.target:
            return self.model_dump_json()
        else:
            return json.dumps({})


class SseEventDbInsert(SseEventBase):
    mediaitem: MediaitemPublic

    @property
    def event(self) -> str:
        return "DbInsert"

    @property
    def data(self) -> str:
        return self.mediaitem.model_dump_json()


class SseEventDbUpdate(SseEventBase):
    mediaitem: MediaitemPublic

    @property
    def event(self) -> str:
        return "DbUpdate"

    @property
    def data(self) -> str:
        return self.mediaitem.model_dump_json()


class SseEventDbRemove(SseEventBase):
    mediaitem: MediaitemPublic

    @property
    def event(self) -> str:
        return "DbRemove"

    @property
    def data(self) -> str:
        return self.mediaitem.model_dump_json()


class SseEventDbClear(SseEventBase):
    """all mediaitems were deleted at once, clients shall reload their collection"""

    @property
    def event(self) -> str:
        return "DbClear"

    @property
    def data(self) -> str:
        # browsers drop events without data
        return json.dumps({})


class SseEventConfigChanged(SseEventBase):
    """the app configuration was saved or reset, clients shall reload the public config"""

    @property
    def event(self) -> str:
        return "ConfigChanged"

    @property
    def data(self) -> str:
        # browsers drop events without data
        return json.dumps({})


class SseEventLogRecord(SseEventBase):
    """basic class for sse events"""

    time: str
    level: str
    message: str
    name: str
    funcName: str
    lineno: str
    # display_notification: bool

    @property
    def event(self) -> str:
        return "LogRecord"

    @property
    def data(self) -> str:
        return self.model_dump_json()


class SseEventOnetimeInformationRecord(SseEventBase):
    """basic class for sse events"""

    version: str
    platform_system: str
    platform_release: str
    platform_machine: str
    platform_python_version: str
    platform_node: str
    platform_cpu_count: int | None
    model: str
    data_directory: Path
    python_executable: str
    disk: dict[str, int | float]

    @property
    def event(self) -> str:
        return "OnetimeInformationRecord"

    @property
    def data(self) -> str:
        return self.model_dump_json()


class SseEventIntervalInformationRecord(SseEventBase):
    """basic class for sse events"""

    cpu_percent: float
    memory: dict[str, int | float]
    cma: dict[str, int | None] | dict[str, None]
    backends: dict[str, dict[str, Any]]
    stats_counter: list[UsageStatsPublic]
    limits_counter: list[ShareLimitsPublic]
    battery_percent: int | None
    temperatures: dict[str, Any]
    mediacollection: dict[str, Any]
    plugins: list[GenericStats]
    pi_throttled_flags: dict[str, bool]

    @property
    def event(self) -> str:
        return "IntervalInformationRecord"

    @property
    def data(self) -> str:
        return self.model_dump_json()


@dataclass
class Client:
    """Class each individual client connected"""

    request: Request
    queue: asyncio.Queue[ServerSentEvent]
    loop: asyncio.AbstractEventLoop | None = None


class SseService:
    def __init__(self):
        # keep track of client connections with each individual request and queue.
        self._clients: list[Client] = []
        self._clients_lock = threading.Lock()

        # on app end a shutdown is requested to stop yielding and so disconnet live sse connections.
        # without stop yielding, uvcorn would wait infinite until all clients close the connection, which they do not do
        self._shutdown: bool = False

    def request_shutdown(self):
        # shutdown request is one way - the app will not recover from this but needs a restart to resume
        logger.debug("sse service shutdown requested to stop yielding messages")
        self._shutdown = True

    def has_clients(self) -> bool:
        with self._clients_lock:
            return bool(self._clients)

    def setup_client(self, client: Client):
        with self._clients_lock:
            self._clients.append(client)
            clients_snapshot = [_client.request.client for _client in self._clients]
        logger.debug(f"SSE clients connected: {clients_snapshot}")

    def remove_client(self, client: Client):
        removed_client = None
        # iterate over client list and remove.
        with self._clients_lock:
            for index, _client in enumerate(self._clients):
                if _client.request is client.request:
                    removed_client = self._clients.pop(index)
                    break
            clients_snapshot = [_client.request.client for _client in self._clients]

        if removed_client is not None:
            logger.debug(f"SSE subscription removed for {removed_client.request.client}")
        logger.debug(f"SSE clients connected: {clients_snapshot}")

    @staticmethod
    def _enqueue(client: Client, sse_event: ServerSentEvent):
        try:
            client.queue.put_nowait(sse_event)
        except asyncio.QueueFull:
            # fail in silence if queue is full - though is critical for init sse messages.
            # on the other side, queue better not infinite if disconnect is not working proper and queue remains getting larger
            pass

    def dispatch_event(self, sse_event_data: SseEventBase, client: Client | None = None):
        if client is not None:
            targets = [client]
        else:
            with self._clients_lock:
                targets = list(self._clients)

        if not targets:
            return

        event_name = sse_event_data.event
        raw_data = sse_event_data.data

        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None

        for target in targets:
            sse_event = ServerSentEvent(
                id=str(uuid.uuid4()),
                event=event_name,
                raw_data=raw_data,
                retry=2000,
            )

            if target.loop is not None and target.loop is not running_loop:
                if not target.loop.is_closed():
                    try:
                        target.loop.call_soon_threadsafe(self._enqueue, target, sse_event)
                    except RuntimeError:
                        # event loop closed concurrently during shutdown
                        pass
            else:
                self._enqueue(target, sse_event)

    async def event_iterator(self, client: Client, timeout: float = 0.0) -> AsyncIterator[ServerSentEvent]:
        # FastAPI handles transport disconnects. Poll the queue so app shutdown
        # can end the stream even when no events are pending.
        starting_time = time.monotonic()
        while not timeout or (time.monotonic() - starting_time < timeout):
            if self._shutdown:
                logger.info("Shutdown requested, stopping event_iterator")
                break

            try:
                yield await asyncio.wait_for(client.queue.get(), timeout=0.5)
            except TimeoutError:
                continue
