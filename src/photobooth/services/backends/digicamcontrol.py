import logging
import time
import urllib.parse
from pathlib import Path

import requests

from ... import TMP_PATH
from ..config.groups.cameras import GroupCameraDigicamcontrol
from .abstractbackend import AbstractBackend, StillRequest

logger = logging.getLogger(__name__)
HTTP_TIMEOUT = 5.0
CAPTURE_HTTP_TIMEOUT = 15.0


class DigicamcontrolBackend(AbstractBackend):
    r"""
    Digicamcontrol backend implementation

    Quirks:
        - using webfrontend only possible via IPv4! Sending requests first to localhost(IPV6) results in timeout,
          retry and a delay of 2 seconds on every request

    How to use Livestream
        - URL: http://localhost:5513/liveview.jpg
        - URL to simple digicamcontrol remoteapp: localhost:5513
        - start liveview:
        - http://localhost:5513/?CMD=LiveViewWnd_Show
        - http://localhost:5513/?CMD=All_Minimize  (issue at least one time to hide live preview, window should not popup on further liveview-starts)
        - stop liveview:
        - http://localhost:5513/?CMD=LiveViewWnd_Hide
        - capture from liveview (bad quality):
        - http://localhost:5513/?CMD=LiveView_Capture

    Capture photo

    via webinterface:
        - capture regular photo:
        http://localhost:5513/?slc=set&param1=session.folder&param2=c:\pictures
        http://localhost:5513/?slc=set&param1=session.filenametemplate&param2=capture1
        http://localhost:5513/?slc=capture&param1=&param2=
        - get session data for debugging:
        - http://localhost:5513/session.json
        - download photos:
        - specific file: http://localhost:5513/image/DSC_0001.jpg
        - last pic taken: http://localhost:5513/?slc=get&param1=lastcaptured&param2= ("returns a character if capture in progress")

    via remotecmd
        - capture regular photo:
        CameraControlRemoteCmd.exe /c capture c:\pictures\capture1.jpg

    """

    def __init__(self, config: GroupCameraDigicamcontrol):
        self._config: GroupCameraDigicamcontrol = config
        super().__init__(
            orientation=config.orientation,
            num_subdevices=1,
            idle_timeout=self._config.camera_standby_when_inactive_time if self._config.camera_standby_when_inactive else None,
        )

    def start(self):
        super().start()

    def stop(self):
        super().stop()

    #
    # INTERNAL FUNCTIONS
    #

    def _handle_switchmode_init(self):
        pass

    def _handle_switchmode_still_mode(self):
        pass

    def _handle_switchmode_video_mode(self):
        self._enable_liveview()

    def _handle_switchmode_standby(self):
        pass

    def _enable_liveview(self):
        logger.debug("enable liveview and minimize windows")
        try:
            with requests.Session() as session:
                r = session.get(f"{self._config.base_url}/?CMD=LiveViewWnd_Show", timeout=HTTP_TIMEOUT)
                r.raise_for_status()
                r = session.get(f"{self._config.base_url}/?CMD=All_Minimize", timeout=HTTP_TIMEOUT)
                r.raise_for_status()
        except Exception as exc:
            logger.error("fail set preview mode! no power? no connection?", exc_info=exc)
        else:
            logger.debug("set preview mode successful")

    def setup_resource(self):
        pass

    def teardown_resource(self):
        # when stopping the backend also stop the livestream by following command.
        # if livestream is stopped, the camera is available to other processes again.
        try:
            with requests.Session() as session:
                session.get(f"{self._config.base_url}/?CMD=LiveViewWnd_Hide", timeout=HTTP_TIMEOUT)
                # not raise_for_status, because we ignore and want to continue stopping the backend
        except Exception as exc:
            logger.debug(f"ignoring error hiding digicamcontrol liveview during teardown: {exc}")

    def run_service(self):
        # start in preview mode
        self._mode_machine.process_switchmode("video")

        preview_failcounter = 0

        with requests.Session() as session:
            while not self._stop_event.is_set():  # repeat until stopped
                with self._hires_lock:
                    req = self._hires_queue.popleft() if self._hires_queue else None

                if req:
                    if isinstance(req, StillRequest):
                        # capture request, afterwards read file to buffer
                        # use ./tmp (same filesystem as ./media) to avoid cross-device EXDEV rename errors
                        tmp_dir = str(Path(TMP_PATH).resolve())

                        logger.info(f"requesting digicamcontrol to store files to {tmp_dir=}")

                        r = session.get(
                            f"{self._config.base_url}/?slc=set&param1=session.folder&param2={urllib.parse.quote(tmp_dir, safe='')}",  # noqa: E501
                            timeout=HTTP_TIMEOUT,
                        )
                        r.raise_for_status()
                        if r.text != "OK":
                            # text = r.text if (not r.headers.get("Content-Type") == "image/jpeg") else "IMAGE-data removed"
                            raise RuntimeError(f"error setting directory, status_code {r.status_code}, text: {r.text}")

                        r = session.get(f"{self._config.base_url}/?slc=capture&param1=&param2=", timeout=CAPTURE_HTTP_TIMEOUT)
                        r.raise_for_status()
                        if r.text != "OK":
                            # text = r.text if (not r.headers.get("Content-Type") == "image/jpeg") else "IMAGE-data removed"
                            raise RuntimeError(f"error capture, digicamcontrol exception, status_code {r.status_code}, text: {r.text}")

                        for attempt in range(10):
                            try:
                                # it could happen that the http request finished, but the image is not yet fully processed;
                                # retry with a little delay again
                                r = session.get(f"{self._config.base_url}/?slc=get&param1=lastcaptured&param2=", timeout=HTTP_TIMEOUT)
                                r.raise_for_status()
                                if r.text in ("-", "?"):  # "-" means capture in progress, "?" means not yet an image captured
                                    error_translation = {"-": "capture still in process", "?": "not yet an image captured"}
                                    raise RuntimeError(f"error retrieving capture, status_code {r.status_code}, text: {error_translation[r.text]}")
                                else:
                                    # at this point it's assumed that r.text holds the filename:
                                    assert r.text
                                    captured_filepath = Path(tmp_dir, r.text)
                                    break  # no else below, its fine, proceed deliver image

                            except Exception as exc:
                                logger.warning(f"still waiting for picture, {attempt=}, retrying. error: {exc}")

                                time.sleep(0.3)
                                continue

                        else:
                            # we failed finally all the attempts - deal with the consequences.
                            logger.critical("finally failed after 10 attempts to capture image!")
                            raise RuntimeError("finally failed after 10 attempts to capture image!")

                        with req.condition:
                            req.result_file = captured_filepath
                            req.condition.notify_all()
                    else:
                        logger.warning(f"this backend does not support {type(req)} requests")
                        continue

                else:
                    self._mode_machine.process_switchmode()

                    if self._mode_machine.active_mode == "standby":
                        time.sleep(0.2)
                        continue

                    try:
                        # r = session.get("http://127.0.0.1:5514/live") #different port also!
                        r = session.get(f"{self._config.base_url}/liveview.jpg", timeout=HTTP_TIMEOUT)
                        r.raise_for_status()

                        if self._lores_data[0].data and (self._lores_data[0].data == r.content):
                            raise RuntimeError(
                                "received same frame again - digicamcontrol liveview might be closed or delivers "
                                "low framerate only. Consider to reduce resolution or Livepreview Framerate."
                            )

                    except Exception as exc:
                        preview_failcounter += 1

                        if preview_failcounter <= 10:
                            logger.warning(f"error capturing frame from DSLR: {exc}")
                            # abort this loop iteration and continue sleeping...
                            time.sleep(0.5)  # add another delay to avoid flooding logs

                            continue  # continue and try in next run to get one...
                        else:
                            logger.critical(f"aborting capturing frame, camera disconnected? {exc}")
                            # raise so ResilientService applies exponential backoff before reconnecting
                            raise RuntimeError(f"Error communicating with digicamcontrol: {exc}") from exc
                    else:
                        preview_failcounter = 0

                    with self._lores_data[0].condition:
                        assert r.content
                        self._lores_data[0].data = r.content
                        self._lores_data[0].condition.notify_all()

                    self._frame_tick()

                    # limit fps to a reasonable amount. otherwise getting liveview.jpg would lead to 100% cpu as it's getting images way too often.
                    self._framerate.wait_until_fps(10)

                # wait for trigger...
                time.sleep(0.05)

        logger.warning("_worker_fun exits")
