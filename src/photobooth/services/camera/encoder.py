"""Converting pictures happens here, never in the thread reading the camera."""

import logging
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile

from ...utils.helper import filename_str_time
from ..backends.utils.rotate_exif import set_exif_orientation
from ..config.groups.cameras import Orientation
from .driver import Picture
from .framerate import Framerate

logger = logging.getLogger(__name__)


class PreviewEncoder:
    """
    One thread with one waiting slot per view. A new picture replaces the waiting one,
    so a slow encoder lowers the preview framerate but never stops the camera from being read.
    """

    def __init__(
        self,
        name: str,
        orientation: Orientation,
        on_frame: Callable[[int, Picture, bytes], None],
        on_error: Callable[[int, Picture, Exception], None],
    ):
        self._orientation: Orientation = orientation
        self._on_frame = on_frame
        self._on_error = on_error
        self._waiting: dict[int | None, tuple[int, Picture]] = {}
        self._condition = threading.Condition()
        self._closed = False
        self.framerate = Framerate()

        self._thread = threading.Thread(name=f"preview_encoder_{name}", target=self._run, daemon=True)
        self._thread.start()

    def offer(self, picture: Picture, generation: int):
        """never blocks. generation is handed back to the callbacks, to tell apart pictures of an earlier connection."""
        with self._condition:
            self._waiting[picture.view] = (generation, picture)
            self._condition.notify()

    def clear(self):
        with self._condition:
            self._waiting.clear()

    def close(self):
        with self._condition:
            self._closed = True
            self._waiting.clear()
            self._condition.notify()

    def _run(self):
        while True:
            with self._condition:
                self._condition.wait_for(lambda: self._waiting or self._closed)
                if self._closed:
                    return
                generation, picture = self._waiting.pop(next(iter(self._waiting)))

            try:
                jpeg = set_exif_orientation(picture.to_jpeg(), self._orientation)
                self.framerate.add_frame()
                self._on_frame(generation, picture, jpeg)
            except Exception as exc:
                self._on_error(generation, picture, exc)


class StillEncoder:
    """Separate threads for photos, so a big picture does not stall the preview. Nothing is dropped."""

    def __init__(self, name: str, orientation: Orientation, file_prefix: str):
        self._orientation: Orientation = orientation
        self._file_prefix = file_prefix
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix=f"still_encoder_{name}")

    def save(self, picture: Picture) -> Future[Path]:
        return self._pool.submit(self._save, picture)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)

    def _save(self, picture: Picture) -> Path:
        with NamedTemporaryFile(
            mode="wb",
            delete=False,
            dir="tmp",
            prefix=f"{filename_str_time()}_{self._file_prefix}_subdevice{picture.view or 0}_",
            suffix=".jpg",
        ) as f:
            path = Path(f.name)

        try:
            picture.save(path)
            set_exif_orientation(path, self._orientation)
        except Exception:
            path.unlink(missing_ok=True)
            raise

        logger.info(f"written image to {path}")

        return path
