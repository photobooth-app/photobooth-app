"""
Manage enabled camera backends and their capture roles. The only way to the cameras.
"""

import asyncio
import dataclasses
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TypeVar, cast

from ..appconfig import appconfig
from ..plugins import pm as pluggy_pm
from ..utils.exceptions import BackendNotRunning, CameraBusy, CaptureFailed, RecordingFailed
from .backends import load_driver
from .base import BaseService
from .camera.base import Camera, UnavailableCamera
from .camera.driver import CameraDriver, Mode
from .camera.framehub import Frame, SourceFrame
from .camera.loop import CameraLoop
from .camera.session import CameraSession
from .config.config_id import ConfigId
from .recorder.video import SoftwareVideoRecorder

logger = logging.getLogger(f"{__name__}-app")

T = TypeVar("T")


class AcquisitionService(BaseService):
    """
    The async methods can be awaited from any event loop, the ones ending in _blocking are for threads.
    camera_id None means the camera configured for the respective role.
    """

    FRAME_TIMEOUT = 2.0  # seconds to wait for a preview frame

    def __init__(self):
        super().__init__()

        self._cameras: dict[ConfigId, Camera] = {}
        self._loop: CameraLoop | None = None
        self._recorder: SoftwareVideoRecorder | None = None
        self._stills_id: ConfigId | None = None
        self._video_id: ConfigId | None = None
        self._multicam_id: ConfigId | None = None
        self._capture_attempts = 1

    def start(self):
        super().start()

        cameras = appconfig.cameras
        issues = list(cameras.save_issues())
        if issues:
            raise RuntimeError(f"Invalid camera configuration: {issues}")

        # Keep a snapshot of the running devices even if settings are saved without Apply.
        self._stills_id = cameras.backend_stills_id
        self._video_id = cameras.backend_video_id
        self._multicam_id = cameras.backend_multicam_id
        self._capture_attempts = cameras.retry_capture

        self._loop = CameraLoop()

        for cfg in cameras.group_backends:
            if not cfg.enabled:
                continue

            camera = self._load_camera(cfg.backend_config)
            try:
                camera.start()
            except Exception as exc:  # one broken camera must not take down the others
                logger.critical(f"could not start camera {cfg.id}: {exc}", exc_info=exc)
                camera = UnavailableCamera(camera.name, exc)

            self._cameras[cfg.id] = camera

        self._recorder = SoftwareVideoRecorder(
            next_frame=self._next_video_source,
            name=self._cameras[self._video_id].name,
        )

        super().started()

    def stop(self):
        """stop cameras"""
        super().stop()

        if self._recorder:
            self._recorder.release_microphone()
            try:
                self._recorder.stop_recording()
            except RecordingFailed:
                logger.exception("Could not finish recording during shutdown")

        for camera_id, camera in self._cameras.items():
            try:
                camera.stop()
            except Exception as exc:
                logger.error(f"error stopping camera {camera_id}: {exc}", exc_info=exc)

        self._cameras.clear()

        if self._loop:
            self._loop.close()
            self._loop = None

        super().stopped()

    def _load_camera(self, backend_config) -> Camera:
        assert self._loop
        name = backend_config.backend_type

        try:
            driver = cast(Callable[..., CameraDriver], load_driver(name))
            return CameraSession(driver(backend_config), self._loop, appconfig.cameras.livestream_framerate)
        except Exception as exc:
            logger.critical(f"could not load camera backend {name}: {exc}", exc_info=exc)
            return UnavailableCamera(name, exc)

    def get_camera(self, camera_id: ConfigId) -> Camera:
        return self._cameras[camera_id]

    def _camera_for(self, camera_id: ConfigId | None, default_id: ConfigId | None) -> tuple[CameraLoop, Camera]:
        if not self.is_running() or not self._loop:
            raise BackendNotRunning

        camera_id = default_id if camera_id is None else camera_id
        assert camera_id

        return self._loop, self._cameras[camera_id]

    def _camera_for_capture(self, camera_id: ConfigId | None, default_id: ConfigId | None) -> tuple[CameraLoop, Camera]:
        loop, camera = self._camera_for(camera_id, default_id)
        self._reject_while_recording(camera)

        return loop, camera

    def _reject_while_recording(self, camera: Camera):
        """a video is not interrupted: nothing may switch or stop its camera meanwhile"""
        if self._recorder and self._recorder.is_recording() and camera is self._cameras.get(self._video_id):
            raise CameraBusy(f"{camera} is recording a video")

    def stats(self):
        """
        Gather stats from active cameras.
        Stats are converted to dict to be processable by JSON lib

        Returns:
            _type_: _description_
        """
        return {camera_id: dataclasses.asdict(camera.stats()) for camera_id, camera in self._cameras.items()}

    def thrill_still(self):
        """called by job processor when a countdown for stills is started"""
        self.prepare_still()
        pluggy_pm.hook.acq_thrill()
        pluggy_pm.hook.acq_thrill_still()

    def thrill_video(self, with_audio: bool = False):
        """called by job processor when a countdown for video is started"""
        if with_audio:
            self.prepare_recording()
        if self._video_id and (camera := self._cameras.get(self._video_id)):
            camera.prepare_video()
        pluggy_pm.hook.acq_thrill()
        pluggy_pm.hook.acq_thrill_video()

    def thrill_multicam(self):
        """called by job processor when a countdown for multicam is started"""
        self.prepare_still(self._multicam_id)
        pluggy_pm.hook.acq_thrill()
        pluggy_pm.hook.acq_thrill_multicam()

    def prepare_still(self, camera_id: ConfigId | None = None):
        """a photo follows soon, the camera can get ready. Does not block."""
        camera_id = self._stills_id if camera_id is None else camera_id
        if camera_id and (camera := self._cameras.get(camera_id)):
            camera.prepare_still()

    def prepare_recording(self):
        """a video with audio follows soon, the microphone can open. Does not block."""
        if self._recorder:
            self._recorder.prepare_audio()

    def release_microphone(self):
        """close the microphone, if it was opened for a recording that does not follow"""
        if self._recorder:
            self._recorder.release_microphone()

    def request_mode(self, camera_id: ConfigId, mode: Mode):
        camera = self._cameras[camera_id]
        self._reject_while_recording(camera)
        camera.request_mode(mode)

    def is_available(self, camera_id: ConfigId | None = None) -> bool:
        """false once the camera is given up on, until then missing preview frames are no reason to close a stream"""
        camera_id = self._video_id if camera_id is None else camera_id
        camera = self._cameras.get(camera_id) if camera_id else None

        return camera.is_available() if camera else False

    async def next_frame(
        self,
        camera_id: ConfigId | None = None,
        view: int | None = None,
        after: int | None = None,
        timeout: float = FRAME_TIMEOUT,
    ) -> Frame:
        """A preview frame newer than the seq given in after, or the next one if None. Keeps the camera awake."""
        loop, camera = self._camera_for(camera_id, self._video_id)

        return await loop.run_async(camera.next_frame(view, after, timeout))

    def _next_video_source(self, after: int | None) -> SourceFrame:
        loop, camera = self._camera_for(None, self._video_id)
        return loop.run(camera.next_source(after, self.FRAME_TIMEOUT))

    def next_frame_blocking(
        self,
        camera_id: ConfigId | None = None,
        view: int | None = None,
        after: int | None = None,
        timeout: float = FRAME_TIMEOUT,
    ) -> Frame:
        loop, camera = self._camera_for(camera_id, self._video_id)

        return loop.run(camera.next_frame(view, after, timeout))

    async def capture_still(self, camera_id: ConfigId | None = None, view: int | None = None) -> Path:
        loop, camera = self._camera_for_capture(camera_id, self._stills_id)

        # plugins may block, so the hooks must not run in the event loop
        await asyncio.to_thread(self._before_still)
        try:
            return await loop.run_async(self._attempts(lambda: camera.capture_still(view)))
        finally:
            # ensure even if failed, the wled is set to standby again
            await asyncio.to_thread(pluggy_pm.hook.acq_after_shot)

    def capture_still_blocking(self, camera_id: ConfigId | None = None, view: int | None = None) -> Path:
        loop, camera = self._camera_for_capture(camera_id, self._stills_id)

        self._before_still()
        try:
            return loop.run(self._attempts(lambda: camera.capture_still(view)))
        finally:
            pluggy_pm.hook.acq_after_shot()

    async def capture_multicam(self, camera_id: ConfigId | None = None) -> list[Path]:
        loop, camera = self._camera_for_capture(camera_id, self._multicam_id)

        await asyncio.to_thread(self._before_multicam)
        try:
            return await loop.run_async(self._attempts(camera.capture_multicam))
        finally:
            await asyncio.to_thread(pluggy_pm.hook.acq_after_shot)

    def capture_multicam_blocking(self, camera_id: ConfigId | None = None) -> list[Path]:
        loop, camera = self._camera_for_capture(camera_id, self._multicam_id)

        self._before_multicam()
        try:
            return loop.run(self._attempts(camera.capture_multicam))
        finally:
            pluggy_pm.hook.acq_after_shot()

    @staticmethod
    def _before_still():
        pluggy_pm.hook.acq_before_shot()
        pluggy_pm.hook.acq_before_get_still()

    @staticmethod
    def _before_multicam():
        pluggy_pm.hook.acq_before_shot()
        pluggy_pm.hook.acq_before_get_multicam()

    async def _attempts(self, capture: Callable[[], Awaitable[T]]) -> T:
        for attempt in range(1, self._capture_attempts):
            try:
                return await capture()
            except CaptureFailed as exc:
                logger.warning(f"capture attempt {attempt}/{self._capture_attempts} failed: {exc}")

        return await capture()

    def start_recording(self, video_framerate: int = 25, with_audio: bool = False, audio_delay: int | None = None) -> Path:
        """audio_delay in ms, the setting of the cameras if None"""
        assert self._recorder, "service needs to be started before using the recorder"

        pluggy_pm.hook.acq_before_shot()
        pluggy_pm.hook.acq_before_get_video()

        delay = appconfig.cameras.audio_delay if audio_delay is None else audio_delay
        try:
            return self._recorder.start_recording(video_framerate, with_audio, delay / 1000)
        except Exception:
            # no video, so no stop_recording() that would set the wled to standby again
            pluggy_pm.hook.acq_after_shot()
            raise

    def stop_recording(self) -> bool:
        """returns True if the video has audio"""
        assert self._recorder, "service needs to be started before using the recorder"

        try:
            pluggy_pm.hook.acq_after_shot()
        except Exception:
            logger.exception("After-shot hook failed while stopping video")
        return self._recorder.stop_recording()
