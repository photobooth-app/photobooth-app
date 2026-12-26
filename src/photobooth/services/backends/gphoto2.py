"""
A DSLR connected by USB, controlled via libgphoto2. The first found is used unless a model is configured.
"""

import logging
import math
import os
import time

import gphoto2 as gp

from ...utils.exceptions import CaptureFailed
from ..camera.driver import CameraDriver, DiscoveredCamera, JpegPicture, Mode, Picture
from ..camera.framerate import Framerate
from ..config.groups.cameras import Gphoto2Parameters, GroupCameraGphoto2

logger = logging.getLogger(__name__)

# errors telling that the camera is gone. Others are about the single action, e.g. no focus was found.
CONNECTION_ERRORS = {
    gp.GP_ERROR_IO,
    gp.GP_ERROR_IO_READ,
    gp.GP_ERROR_IO_WRITE,
    gp.GP_ERROR_IO_USB_CLEAR_HALT,
    gp.GP_ERROR_IO_USB_FIND,
    gp.GP_ERROR_IO_USB_CLAIM,
    gp.GP_ERROR_TIMEOUT,
    gp.GP_ERROR_MODEL_NOT_FOUND,
}


def _connected_cameras() -> list[tuple[str, str]]:
    """model and port of each. Only looks at what USB tells about the devices, the cameras are not contacted"""
    cameras = gp.Camera.autodetect()

    return [(cameras.get_name(index), cameras.get_value(index)) for index in range(cameras.count())]


def _jpeg_of(files: list[tuple[str, str]]) -> tuple[str, str] | None:
    return next((file for file in files if os.path.splitext(file[1])[1].lower() in (".jpg", ".jpeg")), None)


class Gphoto2Driver(CameraDriver):
    file_prefix = "gphoto2"
    # not every camera has a live view, so it runs only if asked for and never just because a photo was taken
    stream_for_stills = False
    MAX_PREVIEW_FAILURES = 10  # in a row, then the camera is connected again
    ERROR_PAUSE = 0.5  # seconds after an error, the camera tends to fail again if asked immediately
    PHOTO_TIMEOUT = 6.0  # seconds from the trigger until the camera reports the photo. Shorter than capture_timeout, to tell the reason
    MAX_DROP_TIME = 0.5  # seconds to get rid of older events, some cameras report something all the time

    def __init__(self, config: GroupCameraGphoto2):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraGphoto2 = config

        self._camera: gp.Camera | None = None
        self._has_preview = True
        self._preview_expected = True
        self._preview_failures = 0
        self._framerate = Framerate()

        logger.info(f"python-gphoto2: {gp.__version__}")
        logger.info(f"libgphoto2: {gp.gp_library_version(gp.GP_VERSION_VERBOSE)}")
        logger.info(f"libgphoto2_port: {gp.gp_port_library_version(gp.GP_VERSION_VERBOSE)}")

        # enable logging to python. need to store callback, otherwise logging does not work.
        # gphoto2 logging is too verbose, reduce mapping
        self._logger_callback = gp.check_result(
            gp.use_python_logging(
                mapping={
                    gp.GP_LOG_ERROR: logging.INFO,
                    gp.GP_LOG_DEBUG: logging.DEBUG - 1,
                    gp.GP_LOG_VERBOSE: logging.DEBUG - 3,
                    gp.GP_LOG_DATA: logging.DEBUG - 6,
                }
            )
        )

    def __str__(self):
        return f"{self.__class__.__name__}:{self._config.camera_model}" if self._config.camera_model else self.__class__.__name__

    @classmethod
    def discover(cls) -> list[DiscoveredCamera]:
        return [DiscoveredCamera(value=model, label=f"{model} ({port})") for model, port in _connected_cameras()]

    def open(self):
        self._has_preview = True
        self._preview_failures = 0
        self.stall_timeout = CameraDriver.stall_timeout

        self._camera = gp.Camera()  # better use a fresh object
        try:
            if self._config.camera_model:
                self._select_model(self._camera, self._config.camera_model)
            self._camera.init()
        except gp.GPhoto2Error as exc:
            logger.debug("error occured, please check https://photobooth-app.org/help/faq#gphoto2-camera-found-but-no-access for troubleshooting.")
            raise ConnectionError(f"Could not connect to camera, error: {exc}") from exc

        # only a hint: the live view works with some cameras that are not listed to have one, e.g. of Sony
        self._preview_expected = bool(self._camera.get_abilities().operations & gp.GP_OPERATION_CAPTURE_PREVIEW)
        if not self._preview_expected:
            logger.info("the camera is not known to have a live view, trying anyway if asked for")

        self._configure(self._config.parameterset_device_init)

    @staticmethod
    def _select_model(camera: gp.Camera, model: str):
        # the port changes whenever the camera is connected, so it is looked up each time
        cameras = _connected_cameras()
        port = next((port for name, port in cameras if name == model), None)
        if port is None:
            raise ConnectionError(f"The camera '{model}' is not connected, found: {[name for name, _ in cameras]}")

        ports = gp.PortInfoList()
        ports.load()
        camera.set_port_info(ports[ports.lookup_path(port)])

        abilities = gp.CameraAbilitiesList()
        abilities.load()
        camera.set_abilities(abilities[abilities.lookup_model(model)])

    def close(self):
        camera, self._camera = self._camera, None
        if camera:
            camera.exit()

    def set_mode(self, mode: Mode):
        parametersets = {
            Mode.PREVIEW: self._config.parameterset_video,
            Mode.STILL: self._config.parameterset_still,
            Mode.STANDBY: self._config.parameterset_standby,
        }
        self._configure(parametersets[mode])

    def read_preview(self, timeout: float) -> Picture | None:
        assert self._camera

        if not self._has_preview:
            time.sleep(self.ERROR_PAUSE)
            return None

        # The camera delivers a picture whenever asked. Fast hosts like the Pi 5 ask too often,
        # then it answers "Camera Not Ready" and floods the logs.
        self._framerate.wait_until_fps(self._config.framerate)
        self._framerate.add_frame()

        try:
            camera_file = self._camera.capture_preview()
            data = memoryview(camera_file.get_data_and_size()).tobytes()
        except gp.GPhoto2Error as exc:
            self._preview_failed(exc)
            return None

        self._preview_expected = True
        self._preview_failures = 0
        self.stall_timeout = CameraDriver.stall_timeout

        return JpegPicture(data)

    def capture_still(self, view: int) -> Picture:
        assert self._camera

        try:
            self._drop_old_events()
            self._camera.trigger_capture()
            captured_files = self._wait_for_files()
        except gp.GPhoto2Error as exc:
            raise self._capture_error("could not take the photo", exc) from exc

        # in RAW+JPEG mode there are more files, in no guaranteed order
        logger.info(f"got {captured_files=}")
        jpeg = _jpeg_of(captured_files)
        if not jpeg:
            time.sleep(self.ERROR_PAUSE)
            if captured_files:
                raise CaptureFailed("no jpeg captured, shooting in raw-only mode?")
            raise CaptureFailed(f"the camera delivered no photo within {self.PHOTO_TIMEOUT}s, maybe it found no focus")

        try:
            camera_file = self._camera.file_get(jpeg[0], jpeg[1], gp.GP_FILE_TYPE_NORMAL)
            data = memoryview(camera_file.get_data_and_size()).tobytes()
        except gp.GPhoto2Error as exc:
            raise self._capture_error("could not download the photo", exc) from exc

        return JpegPicture(data, view=view)

    def _preview_failed(self, exc: gp.GPhoto2Error):
        if exc.code == gp.GP_ERROR_NOT_SUPPORTED:
            self._no_live_view(str(exc))
        else:
            self._preview_failures += 1
            if self._preview_failures <= self.MAX_PREVIEW_FAILURES:
                logger.warning(f"error capturing frame from DSLR: {exc}")
            elif self._preview_expected or exc.code in CONNECTION_ERRORS:
                raise RuntimeError(f"Error communicating with the camera: {exc}") from exc
            else:
                self._no_live_view(str(exc))

        time.sleep(self.ERROR_PAUSE)

    def _no_live_view(self, reason: str):
        """reconnecting does not help, and photos work without live view"""
        if self.stall_timeout != math.inf:
            logger.warning(f"the camera has no live view: {reason}")
            self.stall_timeout = math.inf

        self._has_preview = self._preview_expected  # no need to try again if libgphoto2 does not know of one either

    def _capture_error(self, message: str, exc: gp.GPhoto2Error) -> Exception:
        """only this photo failed, or the camera needs to be connected again"""
        time.sleep(self.ERROR_PAUSE)

        return exc if exc.code in CONNECTION_ERRORS else CaptureFailed(f"{message}: {exc}")

    def _drop_old_events(self):
        """A file the camera reported after we stopped waiting for it would be taken for the next photo."""
        assert self._camera
        deadline = time.monotonic() + self.MAX_DROP_TIME

        while time.monotonic() < deadline:
            event_type, event_data = self._camera.wait_for_event(10)

            if event_type == gp.GP_EVENT_TIMEOUT:
                return
            if event_type == gp.GP_EVENT_FILE_ADDED:
                logger.warning(f"ignoring {event_data.folder}/{event_data.name}, it is from before this photo")

    def _wait_for_files(self) -> list[tuple[str, str]]:
        """
        Folder and name of the files of the photo. The event queue needs to be emptied, otherwise the next capture might fail.
        https://github.com/jim-easterbrook/python-gphoto2/issues/65#issuecomment-433615025
        """
        assert self._camera

        files: list[tuple[str, str]] = []
        deadline = time.monotonic() + self.PHOTO_TIMEOUT

        while (remaining := deadline - time.monotonic()) > 0:
            event_type, event_data = self._camera.wait_for_event(math.ceil(min(remaining, 2.0) * 1000))

            if event_type == gp.GP_EVENT_FILE_ADDED:
                files.append((event_data.folder, event_data.name))
            elif event_type == gp.GP_EVENT_CAPTURE_COMPLETE:
                break
            # not every camera tells that it is done, 2s of silence after the JPEG do. Before the JPEG, silence only means
            # it is busy, e.g. with a long exposure or storing the RAW.
            elif event_type == gp.GP_EVENT_TIMEOUT and _jpeg_of(files):
                break

        return files

    def _configure(self, parameterset: list[Gphoto2Parameters]):
        assert self._camera
        camera_config = self._camera.get_config()

        for parameter in parameterset:
            if parameter.enabled:
                try:
                    self._update_setting(camera_config, parameter.name, parameter.value)
                except Exception as exc:
                    logger.warning(f"Error setting config '{parameter.name}' to '{parameter.value}': {exc}. It will be ignored.")

        self._camera.set_config(camera_config)  # write all at once to camera

    def _update_setting(self, camera_config, name: str, value: str):
        if name == "" or value == "":
            raise ValueError(f"setting is missing name '{name}' or value '{value}'")

        child = camera_config.get_child_by_name(name)
        if child.get_readonly():
            raise PermissionError(f"'{name}' is readonly!")

        # cast the new value according to the type of the setting
        widget_type = child.get_type()
        if widget_type == gp.GP_WIDGET_TEXT:
            value_casted = str(value)
        elif widget_type in (gp.GP_WIDGET_RADIO, gp.GP_WIDGET_MENU):
            # validate before sending, the choices may differ by the selected mode of the camera
            choices = list(child.get_choices())
            if value not in choices:
                raise ValueError(f"{value} is not an option for '{name}' in current mode. Available choices are {choices}")
            value_casted = str(value)
        elif widget_type == gp.GP_WIDGET_TOGGLE:
            value_casted = 1 if str(value).lower() in ("true", "1") else 0
        else:
            raise RuntimeError(f"The app does not support the type of the setting '{name}'")

        value_old = child.get_value()
        child.set_value(value_casted)
        logger.debug(f"Camera setting '{name}' changed from '{value_old}' to '{value}'")
