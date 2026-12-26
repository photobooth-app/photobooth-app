"""Converting pictures happens here, never in the thread reading the camera."""

import logging
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from tempfile import NamedTemporaryFile

from ...utils.helper import filename_str_time
from ..backends.utils.rotate_exif import set_exif_orientation
from ..config.groups.cameras import Orientation
from .driver import Picture

logger = logging.getLogger(__name__)


class PreviewEncoder:
    """Run JPEG conversions on one worker. The FrameHub limits outstanding work per view."""

    def __init__(self, name: str, orientation: Orientation):
        self._orientation = orientation
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"preview_encoder_{name}")

    def encode(self, picture: Picture) -> Future[bytes]:
        return self._pool.submit(self._encode, picture)

    def _encode(self, picture: Picture) -> bytes:
        return set_exif_orientation(picture.to_jpeg(), self._orientation)

    def close(self):
        self._pool.shutdown(wait=False, cancel_futures=True)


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
        jpeg = set_exif_orientation(picture.to_jpeg(), self._orientation)
        file = NamedTemporaryFile(
            mode="wb",
            delete=False,
            dir="tmp",
            prefix=f"{filename_str_time()}_{self._file_prefix}_subdevice{picture.view or 0}_",
            suffix=".jpg",
        )
        path = Path(file.name)

        try:
            with file:
                file.write(jpeg)
        except Exception:
            path.unlink(missing_ok=True)
            raise

        logger.info(f"written image to {path}")

        return path
