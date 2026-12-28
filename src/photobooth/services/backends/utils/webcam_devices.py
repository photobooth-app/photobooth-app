"""the webcams the system knows, without opening a stream"""

import logging
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

import av

from ...camera.driver import DiscoveredCamera

logger = logging.getLogger(__name__)


def connected_cameras() -> list[DiscoveredCamera]:
    """of each: what to enter in the settings, its name, and where to find it if the name alone does not tell"""
    if sys.platform == "linux":
        return _linux()

    return _windows() if sys.platform == "win32" else _darwin()


# struct v4l2_capability of the Linux kernel: driver, card, bus_info, version, capabilities, device_caps, reserved
_V4L2_CAPABILITY = struct.Struct("16s32s32sIII12x")
_VIDIOC_QUERYCAP = 0x80685600  # the same on x86 and ARM
_V4L2_CAP_VIDEO_CAPTURE = 0x00000001


def _query_capability(file: Path) -> tuple[str, str, int]:
    """name, bus and capabilities of a video device of Linux"""
    import fcntl  # not there on Windows

    capability = bytearray(_V4L2_CAPABILITY.size)
    fd = os.open(file, os.O_RDWR | os.O_NONBLOCK)
    try:
        fcntl.ioctl(fd, _VIDIOC_QUERYCAP, capability)
    finally:
        os.close(fd)

    _, card, bus_info, _, _, device_caps = _V4L2_CAPABILITY.unpack(capability)
    name, bus = (value.split(b"\0")[0].decode(errors="replace").strip() for value in (card, bus_info))

    return name, bus, device_caps


def _video_devices() -> list[Path]:
    return list(Path("/dev").glob("video*"))


def _capture_devices() -> dict[Path, str]:
    """device files that deliver pictures and the names of their cameras"""
    devices: dict[Path, str] = {}

    for file in sorted(_video_devices(), key=lambda file: (len(file.name), file.name)):
        try:
            name, bus, capabilities = _query_capability(file)
        except OSError as exc:
            logger.debug(f"skipping {file}: {exc}")
            continue

        # the Pi has devices for its own camera and codecs, virtual cameras are the only ones of interest here
        internal = bus.startswith("platform:") and "loopback" not in bus
        # a webcam has a device for metadata too
        if capabilities & _V4L2_CAP_VIDEO_CAPTURE and not internal:
            devices[file] = name

    return devices


def _device_links(folder: str) -> dict[Path, str]:
    """persistent names of the device files"""
    links: dict[Path, str] = {}
    for link in sorted(Path(folder).glob("*")):
        links.setdefault(link.resolve(), str(link))

    return links


def _linux() -> list[DiscoveredCamera]:
    devices = _capture_devices()
    by_id, by_path = _device_links("/dev/v4l/by-id"), _device_links("/dev/v4l/by-path")

    # Identical cameras without a serial number share one id, after a restart it may belong to the other one.
    # The USB port they are connected to tells them apart.
    ambiguous = {name for file, name in devices.items() if file not in by_id}

    return [
        DiscoveredCamera(value=(by_path if name in ambiguous else by_id).get(file, str(file)), label=f"{name} ({file})")
        for file, name in devices.items()
    ]


def _windows() -> list[DiscoveredCamera]:
    # Only the names of DirectShow open a camera. Windows may call the same one differently elsewhere, e.g. the built-in
    # cameras of a Surface, and virtual cameras are no devices for Windows at all.
    try:
        devices = av.enumerate_input_devices("dshow")
    except OSError as exc:  # FFmpeg fails if there is no camera, and also if there is no audio input at all
        logger.info(f"DirectShow lists no devices: {exc}")
        return []

    names = sorted({device.description for device in devices if "video" in device.media_types})

    return [DiscoveredCamera(value=name, label=name) for name in names]


# The names are asked from the system. PyAV could list the devices as well, but changes the log level of the whole app meanwhile.
def _darwin() -> list[DiscoveredCamera]:
    result = subprocess.run(["system_profiler", "SPCameraDataType"], capture_output=True, text=True)

    # Match lines with exactly 4 spaces, ending with a colon, with no additional colons inside
    names: list[str] = re.findall(r"^\s{4}([^\n:]+):\s*$", result.stdout, re.MULTILINE)
    return [DiscoveredCamera(value=name.strip(), label=name.strip()) for name in names]
