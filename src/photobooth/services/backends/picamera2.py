"""
A camera connected to a Raspberry Pi, controlled via picamera2/libcamera.

The live view is encoded by picamera2 (hardware on the Pi 4), photos are only copied
out of the camera's buffer here and converted to JPEG by the encoder thread of the session.
"""

import io
import logging
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime

import piexif
import simplejpeg
from libcamera import Transform, controls  # type: ignore
from picamera2 import Picamera2  # type: ignore
from picamera2.allocators import PersistentAllocator  # type: ignore
from picamera2.encoders import MJPEGEncoder, Quality  # type: ignore
from picamera2.outputs import FileOutput  # type: ignore

from ..camera.base import CameraStats
from ..camera.driver import CameraDriver, DiscoveredCamera, JpegPicture, Mode, Picture
from ..config.groups.cameras import GroupCameraPicamera2

logger = logging.getLogger("app_picamera2")


@dataclass
class Picamera2Stats(CameraStats):
    exposure_time_ms: float | None = None
    lens_position: float | None = None
    again: float | None = None
    dgain: float | None = None
    lux: float | None = None
    colour_temperature: int | None = None
    sharpness: int | None = None


class LatestFrame(io.BufferedIOBase):
    """the encoder of picamera2 writes here from its own thread"""

    def __init__(self):
        self._condition = threading.Condition()
        self._frame: bytes | None = None

    def write(self, buf) -> int:
        with self._condition:
            self._frame = bytes(buf)
            self._condition.notify_all()

        return len(buf)

    def take(self, timeout: float) -> bytes | None:
        """the newest frame not taken yet"""
        with self._condition:
            self._condition.wait_for(lambda: self._frame is not None, timeout)
            frame, self._frame = self._frame, None

        return frame


class ClosingPersistentAllocator(PersistentAllocator):
    """
    Keeps the buffers of every mode like its base, and closes the dma heap as well.

    picamera2 leaves the heap open, one more file each time a camera is opened, even if that fails.
    It calls close() when the allocator is deleted.
    """

    def close(self):
        # taken away first, it must not be closed twice if picamera2 does it one day
        heap, self.dmaHeap = self.dmaHeap, None
        try:
            super().close()
        finally:
            if heap is not None:
                heap.close()


class Picamera2Picture(Picture):
    """
    A photo copied out of the camera's buffer, in one of the RGB formats of the camera.

    Converted like picamera2 does it in capture_file, which is faster than its PIL based helpers,
    but that one is bound to the camera's buffer.
    """

    COLORSPACES = {"BGR888": "RGB", "RGB888": "BGR", "XBGR8888": "RGBX", "XRGB8888": "BGRX"}

    def __init__(self, buffer, stream_config: dict, metadata: dict, camera_id: str, quality: int):
        super().__init__()
        self._buffer = buffer
        self._stream_config = stream_config
        self._metadata = metadata
        self._camera_id = camera_id
        self._quality = quality

    def to_jpeg(self) -> bytes:
        width, height = self._stream_config["size"]
        pixel_format = self._stream_config["format"]
        channels = 4 if pixel_format.startswith("X") else 3
        rows = self._buffer[: height * self._stream_config["stride"]].reshape(height, self._stream_config["stride"])
        pixels = rows[:, : width * channels].reshape(height, width, channels)
        if not pixels.flags.c_contiguous:  # rows are padded
            pixels = pixels.copy()

        jpeg = simplejpeg.encode_jpeg(pixels, self._quality, self.COLORSPACES[pixel_format], "420")

        # insert the EXIF data of the capture after the start of image marker
        exif = self._exif()
        return jpeg[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + jpeg[2:]

    def _exif(self) -> bytes:
        now = datetime.now().strftime("%Y:%m:%d %H:%M:%S")
        image_ifd = {
            piexif.ImageIFD.Make: "Raspberry Pi",
            piexif.ImageIFD.Model: self._camera_id,
            piexif.ImageIFD.Software: "Picamera2",
            piexif.ImageIFD.DateTime: now,
        }
        exif_ifd: dict[int, str | int | tuple[int, int]] = {piexif.ExifIFD.DateTimeOriginal: now}
        if "ExposureTime" in self._metadata:
            exif_ifd[piexif.ExifIFD.ExposureTime] = (self._metadata["ExposureTime"], 1_000_000)
        if "AnalogueGain" in self._metadata:
            exif_ifd[piexif.ExifIFD.ISOSpeedRatings] = int(self._metadata["AnalogueGain"] * self._metadata.get("DigitalGain", 1) * 100)

        return piexif.dump({"0th": image_ifd, "Exif": exif_ifd})


def _connected_cameras() -> list[tuple[int, str]]:
    """number and model of each"""
    # libcamera knows webcams too, but there are better backends for them
    return [(camera["Num"], camera["Model"]) for camera in Picamera2.global_camera_info() if "/usb" not in camera["Id"]]


class Picamera2Driver(CameraDriver):
    file_prefix = "picamera2"
    can_preview_in_still_mode = True
    FRAME_WAIT = 1.5  # e.g. out of CMA memory after switching the mode, the camera stops delivering
    ENCODER_MAX = 1920  # the JPEG encoder of the Pi 4 cuts off what is wider
    CAPTURE_WAIT = 5.0  # seconds to wait for the frame of a photo

    def __init__(self, config: GroupCameraPicamera2):
        # the picture is flipped by libcamera already, there is nothing left to rotate
        super().__init__(
            orientation="1: 0°",
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
            resting_mode=config.default_mode,
        )
        self._config: GroupCameraPicamera2 = config

        # 90°/270° are not exposed by picamera2
        flips = {"1": {}, "2": {"hflip": True}, "3": {"hflip": True, "vflip": True}, "4": {"vflip": True}}
        if config.orientation[0] not in flips:
            logger.warning("Picamera2 only supports 0/180° angles, 90/270° are not supported. Fallback no transform.")
        self._transform = Transform(**flips.get(config.orientation[0], {}))

        self._camera: Picamera2 | None = None
        self._encoder: MJPEGEncoder | None = None
        self._configurations: dict[Mode, dict] = {}
        self._running: Mode | None = None  # the configuration the camera runs with, None if stopped
        self._frames = LatestFrame()
        self._metadata: dict = {}

    def __str__(self):
        return f"{self.__class__.__name__}:{self._config.camera_num}"

    @classmethod
    def discover(cls) -> list[DiscoveredCamera]:
        return [DiscoveredCamera(value=str(number), label=f"{model} ({number})") for number, model in _connected_cameras()]

    def open(self):
        tuning = None
        if self._config.optimized_lowlight_short_exposure:
            try:
                tuning = self._get_optimized_short_lowlight_tuning()
                logger.info("optimized tuningfile for low light loaded")
            except Exception as exc:
                logger.warning(f"error getting optimized lowlight tuning: {exc}")

        self._camera = Picamera2(camera_num=self._config.camera_num, tuning=tuning, allocator=ClosingPersistentAllocator())

        # used for photos and the live view during the countdown
        self._configurations[Mode.STILL] = self._camera.create_still_configuration(
            **self._streams((self._config.cam_resolution_width, self._config.cam_resolution_height)),
            controls=self._controls(self._config.framerate_still_mode),
        )
        # used for the permanent live view
        self._configurations[Mode.PREVIEW] = self._camera.create_video_configuration(
            **self._streams((self._config.video_resolution_width, self._config.video_resolution_height)),
            controls=self._controls(self._config.framerate_video_mode),
        )
        self._encoder = MJPEGEncoder()

        logger.info(f"camera_properties: {self._camera.camera_properties}")
        logger.info(f"camera_controls: {self._camera.camera_controls}")

    def close(self):
        camera, self._camera = self._camera, None
        if camera:
            try:
                self._stop(camera)
            finally:
                camera.close()  # so it can be used by other processes, or be opened again

    def set_mode(self, mode: Mode):
        if mode is Mode.STANDBY:
            assert self._camera
            self._stop(self._camera)
        else:
            self._run(mode)

    def read_preview(self, timeout: float) -> Picture | None:
        assert self._camera

        # picamera2 keeps the last finished frame for the application, and with it one of the few buffers. Unless every
        # frame is taken, the camera loses a third of them after switching the mode once. Raises if none arrives.
        self._metadata = self._camera.capture_metadata(wait=self.FRAME_WAIT)

        frame = self._frames.take(0.02)

        return JpegPicture(frame) if frame else None

    def capture_still(self, view: int) -> Picture:
        triggered = time.monotonic_ns()
        self._run(Mode.STILL)
        assert self._camera

        # The camera exposes one frame after the other, so the next one to arrive was exposed before the trigger.
        # Take the first one whose exposure started afterwards.
        request = self._camera.capture_request(wait=self.CAPTURE_WAIT, flush=triggered)
        try:
            buffer = request.make_buffer("main")  # a copy
            metadata = request.get_metadata()
        finally:
            request.release()

        return Picamera2Picture(
            buffer, dict(self._camera.camera_config["main"]), metadata, self._camera.camera.id, self._config.original_still_quality
        )

    def extend_stats(self, stats: CameraStats) -> CameraStats:
        metadata = self._metadata
        if not metadata:
            return stats

        def rounded(name: str, factor: float = 1) -> float | None:
            value = metadata.get(name)
            return None if value is None else round(value * factor, 2)

        return Picamera2Stats(
            **asdict(stats),
            exposure_time_ms=rounded("ExposureTime", 0.001),
            lens_position=rounded("LensPosition"),
            again=rounded("AnalogueGain"),
            dgain=rounded("DigitalGain"),
            lux=rounded("Lux"),
            colour_temperature=metadata.get("ColourTemperature"),
            sharpness=metadata.get("FocusFoM"),
        )

    def _run(self, mode: Mode):
        """run the camera with the configuration of the mode"""
        assert self._camera and self._encoder

        if mode is self._running:
            return

        if self._running is None:
            self._camera.configure(self._configurations[mode])
            self._camera.start()
        else:
            self._camera.stop_encoder()
            # fails if picamera2 cannot allocate the buffers, the session opens the camera again
            self._camera.switch_mode(self._configurations[mode])

        self._running = mode
        self._frames.take(0)  # of the previous configuration
        self._camera.start_encoder(self._encoder, FileOutput(self._frames), quality=Quality[self._config.videostream_quality])

    def _stop(self, camera: Picamera2):
        # https://github.com/raspberrypi/picamera2/issues/576
        if self._running is not None:
            self._running = None
            self._metadata = {}
            camera.stop_encoder()
            camera.stop()

    def _lores_size(self) -> tuple[int, int]:
        """
        The size of the live view and the videos, the same in both modes. It is smaller than the photo by the factor set,
        further if it did not fit into the frame of the video mode or the hardware encoder.
        """
        config = self._config
        width = config.cam_resolution_width / config.preview_resolution_reduce_factor
        height = config.cam_resolution_height / config.preview_resolution_reduce_factor
        max_width = min(config.cam_resolution_width, config.video_resolution_width, self.ENCODER_MAX)
        max_height = min(config.cam_resolution_height, config.video_resolution_height, self.ENCODER_MAX)
        scale = min(1.0, max_width / width, max_height / height)

        return int(width * scale) & ~1, int(height * scale) & ~1

    def _streams(self, main_size: tuple[int, int]) -> dict:
        return {
            "main": {"size": main_size},
            "lores": {"size": self._lores_size()},
            "encode": "lores",
            "display": "lores",
            "buffer_count": 3,
            "transform": self._transform,
        }

    def _controls(self, framerate: int) -> dict:
        """part of the configuration, switching the mode resets controls set otherwise"""
        assert self._camera
        result: dict = {"FrameRate": framerate}

        if "AfMode" in self._camera.camera_controls:
            result["AfMode"] = controls.AfModeEnum.Continuous
        if "AfSpeed" in self._camera.camera_controls:
            result["AfSpeed"] = controls.AfSpeedEnum.Fast
        if self._config.optimized_lowlight_short_exposure:
            result["AeExposureMode"] = controls.AeExposureModeEnum.Short

        return result

    def _load_default_tuning(self) -> dict:
        with Picamera2(camera_num=self._config.camera_num) as camera:
            file_name = f"{camera.camera_properties['Model']}.json"

        return Picamera2.load_tuning_file(file_name)

    def _get_optimized_short_lowlight_tuning(self) -> dict:
        """Every camera tuning file usually has at least "normal", "short" and "long" exposure modes.
        We modify the short one and switch to this exposure mode after turning on the camera.
        """
        tuning = self._load_default_tuning()
        algo = Picamera2.find_tuning_algo(tuning, "rpi.agc")

        # lower boundary at (100,1.0)
        # sequence raising exposure is raising shutter to 1000, then gain (here 1.0 also).
        # so it will continue raising shutter time to 2000, then gain to 2.0
        # 16000 == 1/63 is considered as reasonable max to capture stills from people in booth
        # so before 16000 is reached, the gain is first set to 14.0 (which is not max but very noisy already)
        # so during setup, one would try to achieve a shutter time in the range 2000-8000 with permanent lighting usually
        shutter = [100, 1000, 2000, 4000, 8000, 16000, 120000]
        gain = [1.0, 1.0, 2.0, 4.0, 8.0, 14.0, 14.0]

        if "channels" in algo:
            algo["channels"][0]["exposure_modes"]["short"] = {"shutter": shutter, "gain": gain}
        else:
            algo["exposure_modes"]["short"] = {"shutter": shutter, "gain": gain}

        return tuning
