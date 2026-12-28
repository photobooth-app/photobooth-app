import io
import itertools
import logging
import os
import shutil
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from tempfile import NamedTemporaryFile
from types import SimpleNamespace
from uuid import uuid4

import av
import numpy as np
import piexif
import pytest
from PIL import Image, ImageChops
from sqlalchemy.orm import Session

from photobooth import PATH_CAMERA_ORIGINAL, PATH_PROCESSED
from photobooth.database.database import engine
from photobooth.database.models import Mediaitem, ShareLimits
from photobooth.services.camera.base import Camera
from photobooth.services.camera.driver import CameraDriver, JpegPicture
from photobooth.services.camera.framehub import SourceFrame
from photobooth.services.camera.loop import CameraLoop
from photobooth.services.camera.session import CameraSession
from photobooth.utils.helper import filename_str_time

logger = logging.getLogger(name=None)


def wait_until(condition: Callable[[], bool], timeout: float = 2.0) -> bool:
    """Wait until the condition is met. Returns False if it is not met within timeout seconds."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)

    return True


def block_until_device_is_running(camera: Camera):
    """Mostly used for testing to ensure the device is up."""
    if not wait_until(camera.is_running, timeout=10):
        raise RuntimeError("abort waiting for startup!")


def frame_source(get_jpeg: Callable[[], bytes]) -> Callable[[int | None], SourceFrame]:
    """what the video recorder reads from, made of a function returning the next jpeg"""
    seq = itertools.count(1)

    def next_frame(after: int | None) -> SourceFrame:
        data = get_jpeg()
        orientation = piexif.load(data)["0th"].get(274, 1) if data.startswith(b"\xff\xd8") else 1
        return SourceFrame(JpegPicture(data), next(seq), orientation)

    return next_frame


@contextmanager
def running_session(
    driver: CameraDriver, retry_delay: float = 0.01, livestream_framerate: int | None = None
) -> Generator[tuple[CameraSession, CameraLoop]]:
    """the driver served by a session like in the acquisition service"""
    loop = CameraLoop()
    session = CameraSession(driver, loop, livestream_framerate)
    session.RETRY_DELAY = retry_delay
    session.start()
    try:
        yield session, loop
    finally:
        session.stop()
        loop.close()


def connected_camera(driver: type[CameraDriver]) -> str:
    """The setting for the first camera found. Without one the test is skipped, except where cameras are known to be connected."""
    cameras = driver.discover()
    if cameras:
        logger.info(f"found {cameras}, using the first")
        return cameras[0].value

    if os.environ.get("PHOTOBOOTH_TEST_CAMERAS"):
        pytest.fail(f"no camera found for {driver.__name__}, but it should be connected")
    pytest.skip(f"no camera found for {driver.__name__}")


def assert_discovery_does_not_disturb(session: CameraSession, loop: CameraLoop, value: str):
    """a camera in use is found as well, and its live view goes on"""
    frame = loop.run(session.next_frame(None, None, 5), timeout=10)

    for _ in range(5):
        assert value in [camera.value for camera in session.driver.discover()]
        for _ in range(3):
            frame = loop.run(session.next_frame(None, frame.seq, 1), timeout=10)

    assert session.is_running()


def backdate_last_share(action_id: str, seconds: float):
    """simulate the time passed since the last share without actually waiting"""
    with Session(engine) as session, session.begin():
        limits = session.get_one(ShareLimits, action_id)
        limits.last_used_at -= timedelta(seconds=seconds)


def is_same(img1: Image.Image, img2: Image.Image):
    # ensure rgb for both before compare, kind of ignore transparency.
    img1 = img1.convert("RGB")
    img2 = img2.convert("RGB")

    # img1.show()
    # img2.show()

    diff = ImageChops.difference(img2, img1)
    logger.info(diff.getbbox())

    # getbbox returns None if all same, otherwise anything that is evalued to false
    return not bool(diff.getbbox())


def video_duration(path: str | Path) -> float:
    with av.open(path) as container:
        dur = float(container.streams[0].duration or 0)
        tb = container.streams[0].time_base
        assert dur, "cannot determine duration (ticks)"
        assert tb, "cannot determine timebase (s/tick)"

        return float(dur * tb)


def get_exiforiented_jpeg(jpeg_bytes_io: io.BytesIO, orientation: int) -> io.BytesIO:
    exif_dict = {"0th": {piexif.ImageIFD.Orientation: orientation}}
    exif_bytes = piexif.dump(exif_dict)

    out_jpeg_bytes_io = io.BytesIO()
    piexif.insert(exif_bytes, jpeg_bytes_io.getvalue(), out_jpeg_bytes_io)

    return out_jpeg_bytes_io


def get_jpeg(dim: tuple[int, int]) -> io.BytesIO:
    im = Image.new("L", dim, "red")
    jpeg_bytes_io = io.BytesIO()
    im.save(jpeg_bytes_io, "jpeg")
    return jpeg_bytes_io


def dummy_mediaitem():
    img = Image.new("RGB", (600, 400), color="grey")
    img_path_original = Path(
        NamedTemporaryFile(
            mode="wb",
            delete=False,
            dir=PATH_CAMERA_ORIGINAL,
            prefix=f"{filename_str_time()}_pytest_dummy_",
            suffix=".jpg",
        ).name  # name from namedtemporaryfile is the whole path.
    )
    # absolute path's dont work for us, make it relative to home.
    img_path_original = img_path_original.relative_to(Path.cwd())

    img.save(img_path_original)
    shutil.copy(img_path_original, PATH_PROCESSED)

    new_item_instance = Mediaitem(
        job_identifier=uuid4(),
        media_type="image",
        captured_original=img_path_original,
        processed=Path(PATH_PROCESSED, img_path_original.name),
        pipeline_config={},
        show_in_gallery=True,
    )

    return new_item_instance


def dummy_animation(filepath: Path, size=(600, 400), num_frames: int = 6, noise_std=100):

    frames = []

    for _ in range(num_frames):
        arr = np.random.normal(127, noise_std, (size[1], size[0], 3)).clip(0, 255).astype(np.uint8)
        frames.append(Image.fromarray(arr, "RGB"))

    durations = [200 + i * 50 for i in range(len(frames))]

    frames[0].save(
        filepath,
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
    )


def get_impl_func_for_plugin(plugin, hook):
    # FIXME: not sure yet, why patch.object(GpioLights,"sm_on_enter_state") does not assert_called() eval True but is still correctly called...
    # working around currently with this function:
    for hookimpl in hook.get_hookimpls():
        if hookimpl.plugin == plugin:  # Match specific plugin instance
            return hookimpl

    # if no plugin matched, we raise an error
    raise AssertionError("Plugin's hook implementation was not found!")


class FakeSounddevice:
    """Stands in for the sounddevice module, so no PortAudio and no microphone is needed. Delivers a tone in real time."""

    BLOCK = 0.01  # seconds

    class PortAudioError(Exception):
        pass

    def __init__(self):
        self.tone_from = 0.0  # silence before this time, clock of time.monotonic()
        self.delivers = True
        self.supported_rates = {48000}
        self.default_rate = 44100
        self.server_runs = True
        self.streams: list[_FakeInputStream] = []
        self._initialized = 1  # by the import

    def _terminate(self):
        if not self._initialized:
            raise self.PortAudioError("PortAudio not initialized")
        self._initialized -= 1

    def _initialize(self):
        if not self.server_runs:
            raise self.PortAudioError("Can't connect to server")
        self._initialized += 1

    def query_devices(self, kind=None):
        return {"default_samplerate": float(self.default_rate)}

    def InputStream(self, samplerate, channels, dtype, callback):
        if samplerate not in self.supported_rates:
            raise self.PortAudioError("Invalid sample rate")

        stream = _FakeInputStream(self, samplerate, callback)
        self.streams.append(stream)
        return stream


class _FakeInputStream:
    CLOCK_OFFSET = 1000.0  # PortAudio may have a clock of its own

    def __init__(self, device: FakeSounddevice, samplerate: int, callback):
        self.samplerate = samplerate
        self.closed = threading.Event()
        self._device = device
        self._callback = callback
        self._thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *args):
        self.closed.set()
        self._thread.join(timeout=2)

    def _run(self):
        frames = round(self.samplerate * self._device.BLOCK)
        start = time.monotonic()
        position = 0
        while not self.closed.wait(max(0.0, start + (position + frames) / self.samplerate - time.monotonic())):
            captured = start + position / self.samplerate
            position += frames

            if not self._device.delivers:
                continue

            times = captured + np.arange(frames) / self.samplerate
            tone = 8000 * np.sin(2 * np.pi * 1000 * times)
            block = np.where(times >= self._device.tone_from, tone, 0).astype(np.int16)

            now = time.monotonic()
            clock = now + self.CLOCK_OFFSET
            time_info = SimpleNamespace(currentTime=clock, inputBufferAdcTime=clock - (now - captured))
            self._callback(block.reshape(-1, 1), frames, time_info, None)
