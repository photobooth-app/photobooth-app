"""The contract between a camera driver and its CameraSession."""

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING

import av

from ..config.groups.cameras import Orientation
from .video import decode_jpeg

if TYPE_CHECKING:
    from .base import CameraStats


class Mode(Enum):
    PREVIEW = "video"
    STILL = "still"
    STANDBY = "standby"


@dataclass(frozen=True)
class DiscoveredCamera:
    value: str  # what to enter in the settings to use the camera
    label: str  # how people recognize it


def device_timestamp(seconds: float) -> float:
    """A timestamp set by the device, if it is on the clock of time.monotonic() (Linux). Otherwise the time of reading."""
    now = time.monotonic()
    return seconds if 0 <= now - seconds < 1.0 else now


class Picture(ABC):
    """What the camera delivered, copied out of its buffers. Converting it is left to the encoder threads."""

    video_requested = False  # set before publication so preview and recorder can share conversions

    def __init__(self, view: int | None = 0, timestamp: float | None = None):
        self.view = view  # None: the picture is valid for all views of the camera
        self.timestamp = time.monotonic() if timestamp is None else timestamp  # time of capture, clock of time.monotonic()

    @abstractmethod
    def to_jpeg(self) -> bytes:
        """May take long, runs in an encoder thread. Must not share mutable state with the driver."""

    def to_video_frame(self) -> av.VideoFrame:
        """Return a frame owned by the recorder. Raw sources can bypass JPEG entirely."""
        return decode_jpeg(self.to_jpeg())


class JpegPicture(Picture):
    """The camera delivered JPEG already."""

    def __init__(self, data: bytes, view: int | None = 0, timestamp: float | None = None):
        super().__init__(view, timestamp)
        self.data = data

    def to_jpeg(self) -> bytes:
        return self.data


class CameraDriver(ABC):
    """
    Talks to the hardware and does nothing else: no threads, queues, retries or timers.

    All methods are called from the same thread, one after the other, so a driver needs no locks.
    Raise CaptureFailed if only the capture did not work, CameraConfigError if retrying is pointless.
    Any other exception makes the session close and open the camera again.
    """

    num_views: int = 1  # multicam cameras have more than one
    still_view: int = 0
    video_view: int = 0
    file_prefix: str = "camera"

    capture_timeout: float = 8.0  # how long a caller waits for a photo
    call_timeout: float = 15.0  # a call taking longer is considered to hang
    stall_timeout: float = 10.0  # no preview picture for this long means the camera is lost
    # stream the preview before and after photos as well, so the next one is quick. False: only if the live view is asked for,
    # otherwise the camera is in the mode STILL during a countdown, and after a photo if the standby is disabled.
    stream_for_stills: bool = True
    # read_preview also works in STILL, so the session switches at the start of a countdown and stays in STILL between shots.
    # False: the live view needs PREVIEW, the session switches to STILL only once the photo is taken.
    can_preview_in_still_mode: bool = False
    # PREVIEW or STILL, the mode between actions, if can_preview_in_still_mode. The other one is used for a countdown.
    default_mode: Mode

    def __init__(self, orientation: Orientation, idle_timeout: float | None, resting_mode: str = "video"):
        self.orientation: Orientation = orientation
        self.idle_timeout = idle_timeout  # seconds without demand until standby, None to never go back to standby
        self.default_mode = Mode.STILL if resting_mode == "photo" else Mode.PREVIEW

    def __str__(self):
        return self.__class__.__name__

    @classmethod
    def discover(cls) -> list[DiscoveredCamera]:
        """
        The connected cameras this driver can use, to suggest them in the settings and to choose one for the tests.

        Unlike the other methods it is called from any thread, also while a camera is in use, which has to be found as well.
        So only ask what is connected: do not start a stream, claim a device or change a setting.

        Drivers ask the system in a function connected_cameras and only build the suggestions here.
        """
        return []

    @abstractmethod
    def open(self):
        """Connect to the camera."""

    @abstractmethod
    def close(self):
        """Release the camera. Needs to work after a failed open and if called twice."""

    def set_mode(self, mode: Mode):  # noqa: B027, optional
        """Configure the camera. STANDBY has to really stop the stream, so the camera can cool down."""

    @abstractmethod
    def read_preview(self, timeout: float) -> Picture | None:
        """Wait for the next preview picture, return None if there is none to show."""

    @abstractmethod
    def capture_still(self, view: int) -> Picture:
        """Take a photo."""

    def capture_multicam(self) -> list[Picture]:
        """Take a photo with all views at once."""
        raise RuntimeError(f"{self} cannot capture multiple views")

    def extend_stats(self, stats: "CameraStats") -> "CameraStats":
        """Add values only this camera knows. Unlike the other methods it is called from any thread."""
        return stats
