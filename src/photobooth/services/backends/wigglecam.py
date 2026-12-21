import logging
import shutil
import time
import uuid
from pathlib import Path

import pynng
from wigglecam.dto import ImageMessage

from ... import DATABASE_PATH, TMP_PATH
from ...utils.helper import filename_str_time
from ..config.groups.cameras import GroupCameraWigglecam
from .abstractbackend import AbstractBackend, MulticamRequest, StillRequest

logger = logging.getLogger(__name__)
CALIBRATION_DATA_PATH = Path(DATABASE_PATH, "multicam_calibration_data")


class WigglecamBackend(AbstractBackend):
    def __init__(self, config: GroupCameraWigglecam):
        self._config = config
        super().__init__(
            orientation=config.orientation,
            num_subdevices=len(self.expected_device_ids()),
            idle_timeout=self._config.camera_standby_when_inactive_time if self._config.camera_standby_when_inactive else None,
        )

        self._pub_trigger: pynng.Pub0 | None = None
        self._sub_lores: pynng.Sub0 | None = None
        self._sub_hires: pynng.Sub0 | None = None

    def start(self):
        super().start()

    def stop(self):
        super().stop()

    def expected_device_ids(self) -> tuple[int, ...]:  # The tuple[int, ...] syntax means a tuple containing any number of integers.
        return tuple(range(len(self._config.devices)))

    def _default_still_subdevice(self) -> int:
        return self._config.index_cam_stills

    def _default_video_subdevice(self) -> int:
        return self._config.index_cam_video

    def setup_resource(self):
        expected_device_ids = self.expected_device_ids()

        if self._config.index_cam_stills not in expected_device_ids:
            raise RuntimeError(f"Configuration error: The device foreseen for stills on index {self._config.index_cam_stills} is not available!")
        if self._config.index_cam_video not in expected_device_ids:
            raise RuntimeError(f"Configuration error: The device foreseen for video on index {self._config.index_cam_video} is not available!")

        def cb_connected(pipe: pynng.Pipe):
            logger.debug(f"Connected to wigglecam node: {pipe.url}")

        # host also subscribes to the hires replies
        self._pub_trigger = pynng.Pub0()
        self._pub_trigger.tcp_keepalive = True  # after several hours network connection could be dropped without data, TODO: check if fixes
        self._pub_trigger.tcp_nodelay = True  # trigger shall send immediately, no msg queueing
        self._pub_trigger.add_post_pipe_connect_cb(cb_connected)
        for node in self._config.devices:
            self._pub_trigger.dial(f"tcp://{node.address}:{node.base_port + 0}", block=False)

        # Listen for lores streams
        self._sub_lores = pynng.Sub0()
        self._sub_lores.add_post_pipe_connect_cb(cb_connected)
        self._sub_lores.subscribe(b"")
        self._sub_lores.tcp_keepalive = True  # after several hours network connection could be dropped without data, TODO: check if fixes
        self._sub_lores.recv_timeout = 1000
        self._sub_lores.recv_max_size = 0  # 0 indicates indefinite max_size, otherwise >1MB is silently ignored
        for node in self._config.devices:
            self._sub_lores.dial(f"tcp://{node.address}:{node.base_port + 1}", block=False)

        # Listen for hires captures
        self._sub_hires = pynng.Sub0()
        self._sub_hires.add_post_pipe_connect_cb(cb_connected)
        self._sub_hires.subscribe(b"")
        self._sub_hires.tcp_keepalive = True  # after several hours network connection could be dropped without data, TODO: check if fixes
        self._sub_hires.recv_timeout = 3000
        self._sub_hires.recv_max_size = 0  # 0 indicates indefinite max_size, otherwise >1MB is silently ignored
        for node in self._config.devices:
            self._sub_hires.dial(f"tcp://{node.address}:{node.base_port + 2}", block=False)

    def teardown_resource(self):
        if self._pub_trigger:
            self._pub_trigger.close()
            self._pub_trigger = None

        if self._sub_lores:
            self._sub_lores.close()
            self._sub_lores = None

        if self._sub_hires:
            self._sub_hires.close()
            self._sub_hires = None

    def _capture_lores(self, index_subdevice: int | None = None) -> bytes:
        assert self._lores_data
        subdevice = self._default_video_subdevice() if index_subdevice is None else index_subdevice

        with self._lores_data[subdevice].condition:
            if not self._lores_data[subdevice].condition.wait(timeout=0.5):
                raise TimeoutError("timeout receiving frames")
            return self._lores_data[subdevice].data

    def _capture_still(self, subdevice_index: int) -> Path:
        # TODO: get highres from the one camera selected, for now get all and return the selected one
        captured_filepaths = self.__request_multicam_files()
        selected_file = captured_filepaths[subdevice_index]
        job_folder = selected_file.parent
        still_path = Path(TMP_PATH, f"{filename_str_time()}_wigglecam_subdevice{subdevice_index}_{selected_file.name}")
        try:
            shutil.move(str(selected_file), str(still_path))
        finally:
            shutil.rmtree(job_folder, ignore_errors=True)
        return still_path

    def _capture_multicam(self) -> list[Path]:
        captured_filepaths = self.__request_multicam_files()
        return captured_filepaths

    def __request_multicam_files(self) -> list[Path]:
        """Trigger a capture request and collect hi-res images from all cameras."""
        assert self._pub_trigger
        assert self._sub_hires
        expected_device_ids = self.expected_device_ids()

        job_uuid = uuid.uuid4()
        self._pub_trigger.send(job_uuid.bytes)

        job_folder = Path(TMP_PATH, f"multicam_job_{job_uuid}")
        job_folder.mkdir(exist_ok=True)

        logger.info(f"triggered multicam still capture, waiting for results... (job id: {job_uuid})")

        # Collect results keyed by device_id
        results: dict[int, Path] = {}
        timestamps: dict[int, int] = {}

        try:
            while len(results) < len(expected_device_ids):
                try:
                    data = self._sub_hires.recv()
                    msg = ImageMessage.from_bytes(data)

                    if msg.job_id != job_uuid:
                        logger.warning(f"warning, old job result received, expected {job_uuid=}, decoded {msg.device_id=}, {msg.job_id=}")
                        continue

                    if msg.device_id not in expected_device_ids:
                        logger.warning(
                            f"warning, unexpected device_id {msg.device_id} result received, ignored! Expected one of {expected_device_ids}."
                        )
                        continue

                    if msg.device_id in results:
                        logger.warning(f"warning, duplicate device_id {msg.device_id} result received, ignored! Maybe wrong configuration?")
                        continue

                    # filename no guarantee for uniqueness, in subfolder it's unique though
                    fname = f"wigglenode_device_id-{msg.device_id}-{msg.timestamp}.jpg"
                    fpath = job_folder / fname
                    with open(fpath, "wb") as f:
                        f.write(msg.jpg_bytes)

                    results[msg.device_id] = fpath
                    timestamps[msg.device_id] = msg.timestamp

                except pynng.exceptions.Timeout:
                    if results:
                        missing = set(expected_device_ids) - results.keys()
                        logger.error(f"got partial results from device-ids {set(results)}, missing from device_ids {missing}!")
                    else:
                        logger.error("timeout waiting for hires captures, no results received!")

                    raise TimeoutError("timeout receiving captures from nodes") from None

            logger.info(f"Finished receiving captures. Results from device-ids '{set(results)}' saved to {job_folder}")
            logger.info(f"timestamps of received images: {timestamps}")

            # Build ordered list according to config.devices
            files_out = [results[i] for i in range(len(self._config.devices)) if i in results]

            if len(files_out) != len(expected_device_ids):
                raise RuntimeError("error collecting all files, mismatch in number of devices vs collected files")

            return files_out
        except Exception:
            shutil.rmtree(job_folder, ignore_errors=True)
            raise

    def run_service(self):
        """Background loop to receive lores frames."""
        assert self._sub_lores
        assert self._sub_hires
        assert self._pub_trigger
        assert self._lores_data

        logger.info("waiting for all nodes to be connected once before starting service.")
        while True:
            all_pub_triggers = len(self._pub_trigger.pipes) == len(self._config.devices)
            all_sub_hires = len(self._sub_hires.pipes) == len(self._config.devices)
            all_sub_lores = len(self._sub_lores.pipes) == len(self._config.devices)

            time.sleep(0.1)

            if (all_sub_hires and all_pub_triggers and all_sub_lores) or self._stop_event.is_set():
                break
            else:
                continue

        while not self._stop_event.is_set():
            with self._hires_lock:
                req = self._hires_queue.popleft() if self._hires_queue else None

            if req:
                with self._mode_machine.ext_mode_switch_lock:
                    self._mode_machine.process_switchmode("still")

                    if isinstance(req, StillRequest):
                        file = self._capture_still(req.subdevice_index)
                        with req.condition:
                            req.result_file = file
                            req.condition.notify_all()
                    elif isinstance(req, MulticamRequest):
                        files = self._capture_multicam()
                        with req.condition:
                            req.result_files = files
                            req.condition.notify_all()
                    else:
                        logger.warning(f"this backend does not support {type(req)} requests")
                        continue

            self._mode_machine.process_switchmode()

            if self._mode_machine.active_mode == "standby":
                time.sleep(0.1)
                continue

            # "produce" next lores-frame
            try:
                data = self._sub_lores.recv()  # timeout after set time during setup
                msg = ImageMessage.from_bytes(data)

                if not (0 <= msg.device_id < len(self._lores_data)):
                    logger.warning(f"unexpected lores device_id {msg.device_id} (configured {len(self._lores_data)} devices), ignored")
                    continue

                # store raw JPEG of all devices. TODO: might need to limit to only one device if it gets overwhelming for low end SBC
                with self._lores_data[msg.device_id].condition:
                    self._lores_data[msg.device_id].data = msg.jpg_bytes
                    self._lores_data[msg.device_id].condition.notify_all()

                if msg.device_id == self._config.index_cam_video:
                    self._frame_tick()

            except pynng.Timeout:
                # this is used to start another loop and have chance to check for a stop_event
                continue
            except Exception as exc:
                logger.error(f"error receiving lores frame: {exc}")
                continue

        logger.debug("run_service loop exited")

    def _handle_switchmode_init(self):
        pass

    def _handle_switchmode_video_mode(self):
        pass

    def _handle_switchmode_still_mode(self):
        pass

    def _handle_switchmode_standby(self):
        pass
