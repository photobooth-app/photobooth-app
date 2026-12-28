"""What the acquisition service knows about a camera."""

import asyncio
from abc import ABC, abstractmethod
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from ...utils.exceptions import CameraUnavailable
from .driver import Mode
from .framehub import Frame, SourceFrame


@dataclass
class CameraStats:
    """
    defines some common stats - if the camera supports, it returns these properties,
    if not, may be 0 or None
    """

    backend_name: str
    mode: str
    device_fps: int
    state: str = ""
    preview_fps: int = 0
    last_error: str | None = None


class Camera(ABC):
    """start and stop are called from outside of the camera loop, coroutines and reserve_photo run in it, everything else is thread-safe."""

    name: str

    @abstractmethod
    def start(self): ...

    @abstractmethod
    def stop(self): ...

    @abstractmethod
    async def capture_still(self, view: int | None) -> Path: ...

    @abstractmethod
    async def capture_multicam(self) -> list[Path]: ...

    @abstractmethod
    async def next_frame(self, view: int | None, after: int | None, timeout: float) -> Frame: ...

    @abstractmethod
    async def next_source(self, after: int | None, timeout: float) -> SourceFrame: ...

    @abstractmethod
    def reserve_photo(self) -> AbstractContextManager[None]:
        """On the camera loop, reserve the camera for the calling task including its hooks and retries."""

    @abstractmethod
    async def reserve_recording(self) -> Event:
        """Reserve until the recorder clears the event belonging to this recording."""

    def request_mode(self, mode: Mode):  # noqa: B027, optional
        """switching is done automatically, this is to hint what comes next"""

    def prepare_still(self) -> bool:
        """Return whether the camera accepted the photo countdown."""
        return False

    def prepare_video(self) -> bool:
        """Return whether the camera accepted the video countdown."""
        return False

    @abstractmethod
    def is_available(self) -> bool:
        """false once the camera is given up on, until then missing preview frames are no failure"""

    @abstractmethod
    def is_running(self) -> bool: ...

    @abstractmethod
    def stats(self) -> CameraStats:
        """cameras may return a subclass with values of their own"""


class UnavailableCamera(Camera):
    """Stands in for a camera that could not be loaded, so the others keep working."""

    def __init__(self, name: str, error: Exception):
        self.name = name
        self._error = f"{name} could not be loaded: {error}"

    def start(self):
        pass

    def stop(self):
        pass

    async def capture_still(self, view: int | None) -> Path:
        raise CameraUnavailable(self._error)

    async def capture_multicam(self) -> list[Path]:
        raise CameraUnavailable(self._error)

    async def next_frame(self, view: int | None, after: int | None, timeout: float) -> Frame:
        await asyncio.sleep(timeout)
        raise TimeoutError(self._error)

    async def next_source(self, after: int | None, timeout: float) -> SourceFrame:
        await asyncio.sleep(timeout)
        raise TimeoutError(self._error)

    def reserve_photo(self) -> AbstractContextManager[None]:
        raise CameraUnavailable(self._error)

    async def reserve_recording(self) -> Event:
        raise CameraUnavailable(self._error)

    def is_available(self) -> bool:
        return False

    def is_running(self) -> bool:
        return False

    def stats(self) -> CameraStats:
        return CameraStats(backend_name=self.name, mode="unknown", device_fps=0, state="failed", last_error=self._error)
