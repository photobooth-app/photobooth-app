"""
Manage enabled camera backends and their capture roles.
"""

import dataclasses
import logging
from importlib import import_module
from pathlib import Path

from ..appconfig import appconfig
from ..plugins import pm as pluggy_pm
from ..utils.exceptions import BackendNotRunning
from .backends.abstractbackend import AbstractBackend
from .backends.encoder.video import SoftwareVideoRecorder
from .base import BaseService
from .config.config_id import ConfigId

logger = logging.getLogger(f"{__name__}-app")


class AcquisitionService(BaseService):
    def __init__(self):
        super().__init__()

        self._backends: dict[ConfigId, AbstractBackend] = {}
        self._recorder: SoftwareVideoRecorder | None = None

    def start(self):
        super().start()

        cameras = appconfig.cameras
        issues = list(cameras.save_issues())
        if issues:
            raise RuntimeError(f"Invalid camera configuration: {issues}")

        # Keep a snapshot of the running devices even if settings are saved without Apply.
        self._backends = {
            cfg.id: self._import_backend(cfg.backend_config.backend_type)(cfg.backend_config) for cfg in cameras.group_backends if cfg.enabled
        }
        self._stills_backend = self.get_backend(cameras.backend_stills_id)
        self._video_backend = self.get_backend(cameras.backend_video_id)
        self._multicam_backend = self.get_backend(cameras.backend_multicam_id)

        for backend in self._backends.values():
            backend.is_video_backend = backend is self._video_backend
            backend.start()

        self._recorder = SoftwareVideoRecorder(self._video_backend)

        super().started()

    def stop(self):
        """stop backends"""
        super().stop()

        for backend in self._backends.values():
            backend.stop()
        self._backends.clear()
        super().stopped()

    def get_backend(self, backend_id: ConfigId) -> AbstractBackend:
        return self._backends[backend_id]

    def stats(self):
        """
        Gather stats from active backends.
        Backend stats are converted to dict to be processable by JSON lib

        Returns:
            _type_: _description_
        """
        acquisition_stats = {}
        for backend_id, backend in self._backends.items():
            stats = dataclasses.asdict(backend.get_stats())
            acquisition_stats[backend_id] = stats

        return acquisition_stats

    def thrill_still(self):
        """called by job processor when a countdown for stills is started"""
        pluggy_pm.hook.acq_thrill()
        pluggy_pm.hook.acq_thrill_still()

    def thrill_video(self):
        """called by job processor when a countdown for video is started"""
        pluggy_pm.hook.acq_thrill()
        pluggy_pm.hook.acq_thrill_video()

    def thrill_multicam(self):
        """called by job processor when a countdown for multicam is started"""
        pluggy_pm.hook.acq_thrill()
        pluggy_pm.hook.acq_thrill_multicam()

    def wait_for_lores_image(self, backend_id: ConfigId | None = None, index_subdevice: int | None = None):

        if not self.is_running():
            raise BackendNotRunning

        backend = self._video_backend if backend_id is None else self.get_backend(backend_id)

        return backend.wait_for_lores_image(index_subdevice=index_subdevice)

    def wait_for_still_file(self, backend_id: ConfigId | None = None, index_subdevice: int | None = None):
        backend = self._stills_backend if backend_id is None else self.get_backend(backend_id)

        pluggy_pm.hook.acq_before_shot()
        pluggy_pm.hook.acq_before_get_still()
        try:
            return backend.wait_for_still_file(index_subdevice=index_subdevice)
        except Exception as exc:
            raise exc
        finally:
            # ensure even if failed, the wled is set to standby again
            pluggy_pm.hook.acq_after_shot()

    def wait_for_multicam_files(self, backend_id: ConfigId | None = None):
        backend = self._multicam_backend if backend_id is None else self.get_backend(backend_id)

        pluggy_pm.hook.acq_before_shot()
        pluggy_pm.hook.acq_before_get_multicam()

        try:
            return backend.wait_for_multicam_files()
        except Exception as exc:
            raise exc
        finally:
            # ensure even if failed, the wled is set to standby again
            pluggy_pm.hook.acq_after_shot()

    def start_recording(self, video_framerate: int = 25) -> Path:
        assert self._recorder, "service needs to be started before using the recorder"

        pluggy_pm.hook.acq_before_shot()
        pluggy_pm.hook.acq_before_get_video()

        file = self._recorder.start_recording(video_framerate)
        return file

    def stop_recording(self):
        assert self._recorder, "service needs to be started before using the recorder"

        pluggy_pm.hook.acq_after_shot()

        self._recorder.stop_recording()

    @staticmethod
    def _import_backend(backend: str):
        # dynamic import of backend

        module_path = f".backends.{backend.lower()}"
        class_name = f"{backend}Backend"
        pkg = ".".join(__name__.split(".")[:-1])  # to allow relative imports

        module = import_module(module_path, package=pkg)
        return getattr(module, class_name)
