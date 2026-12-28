import hashlib
import logging
from itertools import cycle
from pathlib import Path

import av
import av.codec
from av.video.reformatter import Interpolation, VideoReformatter
from simplejpeg import encode_jpeg_yuv_planes

from ...utils.metrics_timer import MetricsTimer
from ..camera.driver import CameraDriver, JpegPicture, Picture
from ..camera.framerate import Framerate
from ..config.groups.cameras import GroupCameraVirtual

logger = logging.getLogger(__name__)


class FolderImageSource:
    """
    Cycle over paths so only the current JPEG needs to be resident.
    """

    def __init__(self, folder: Path):
        self.folder = folder

        self.jpeg_paths = sorted(folder.glob("*.jpg"), key=lambda p: p.stem)
        if not self.jpeg_paths:
            raise RuntimeError(f"No JPEGs found in {folder}")

        self.iter = (path.read_bytes() for path in cycle(self.jpeg_paths))

    def close(self):
        self.iter.close()


class VirtualCameraDriver(CameraDriver):
    file_prefix = "virtualcamera"
    can_preview_in_still_mode = True
    asset_file = Path(__file__).parent.joinpath("assets", "backend_virtualcamera", "video", "demovideo.mp4").resolve()
    asset_still_file = Path(__file__).parent.joinpath("assets", "backend_virtualcamera", "video", "hires.jpg").resolve()
    asset_nominal_fps = 25
    asset_extracted_folder = Path.home() / ".photobooth-data" / "virtualcamera"

    def __init__(self, config: GroupCameraVirtual):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraVirtual = config
        self.num_views = config.emulate_multicam_capture_devices

        self._folder_image_source: FolderImageSource | None = None
        self._framerate = Framerate()
        self._skip_accumulator = 0.0

    def open(self):
        with MetricsTimer(f"ensure unpacked demo video exists at {self.asset_extracted_folder}"):
            self.ensure_extracted(self.asset_file, self.asset_extracted_folder)

        self._folder_image_source = FolderImageSource(self.asset_extracted_folder)

    def close(self):
        if self._folder_image_source:
            self._folder_image_source.close()
            self._folder_image_source = None

    def _next_image(self) -> bytes:
        """the next image of the demo video, skipping some if the video has a higher framerate than configured"""
        assert self._folder_image_source
        ratio = self.asset_nominal_fps / self._config.framerate

        while True:
            image = next(self._folder_image_source.iter)
            self._skip_accumulator += 1.0
            if self._skip_accumulator >= ratio:
                self._skip_accumulator -= ratio
                return image

    def read_preview(self, timeout: float) -> Picture | None:
        self._framerate.wait_until_fps(self._config.framerate)
        self._framerate.add_frame()

        return JpegPicture(self._next_image(), view=None)

    def capture_still(self, view: int) -> Picture:
        data = self.asset_still_file.read_bytes() if self._config.emulate_hires_static_still else self._next_image()

        return JpegPicture(data, view=view)

    def capture_multicam(self) -> list[Picture]:
        return [self.capture_still(view) for view in range(self.num_views)]

    @staticmethod
    def file_hash(path: Path) -> str:
        with path.open("rb") as file:
            return hashlib.file_digest(file, "sha256").hexdigest()

    @classmethod
    def ensure_extracted(cls, asset_file: Path, asset_extracted_folder: Path):
        done_file = asset_extracted_folder / "extraction.done"

        # Compute hash of input video to detect changes
        current_hash = cls.file_hash(asset_file)

        # Case 1: No sentinel → extract
        if not done_file.exists():
            cls.extract_all(asset_file, asset_extracted_folder, current_hash)
            return

        # Case 2: Sentinel exists → verify hash
        try:
            stored_hash = done_file.read_text().strip()
        except OSError:
            stored_hash = ""
        if stored_hash != current_hash:
            # asset video changed → rebuild
            for f in asset_extracted_folder.glob("*.jpg"):
                f.unlink()

            cls.extract_all(asset_file, asset_extracted_folder, current_hash)
            return

        # Case 3: Sentinel exists but directory empty → rebuild
        if not any(asset_extracted_folder.glob("*.jpg")):
            cls.extract_all(asset_file, asset_extracted_folder, current_hash)
            return

    @classmethod
    def extract_all(cls, asset_file: Path, folder_out: Path, asset_hash: str):
        folder_out.mkdir(parents=True, exist_ok=True)

        cls.extract_jpegs_from_video(asset_file, folder_out)

        # Write sentinel atomically
        done_file = folder_out / "extraction.tmp"
        done_file.write_text(asset_hash)
        done_file.replace(folder_out / "extraction.done")  # rename fails on Windows if it exists

    @classmethod
    def extract_jpegs_from_video(cls, file_in: Path, folder_out: Path):

        reformatter = VideoReformatter()

        with av.open(file_in, mode="r") as input_device:
            input_stream = input_device.streams.video[0]
            input_stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO
            input_stream.codec_context.thread_count = 0

            rW = input_stream.codec_context.width
            rH = input_stream.codec_context.height

            for i, frame in enumerate(input_device.decode(input_stream)):
                resized_frame = reformatter.reformat(frame, width=rW, height=rH, interpolation=Interpolation.BILINEAR, format="yuv420p").to_ndarray()

                with open(folder_out / f"{i:04d}.jpg", "wb") as fout:
                    fout.write(
                        encode_jpeg_yuv_planes(
                            Y=resized_frame[:rH],
                            U=resized_frame.reshape(rH * 3, rW // 2)[rH * 2 : rH * 2 + rH // 2],
                            V=resized_frame.reshape(rH * 3, rW // 2)[rH * 2 + rH // 2 :],
                            quality=85,
                            fastdct=True,
                        )
                    )
