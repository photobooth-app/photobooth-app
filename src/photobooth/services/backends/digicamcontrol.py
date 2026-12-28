r"""
A DSLR on Windows, controlled via the web server of the digiCamControl software (https://digicamcontrol.com).

How the web server behaves, read from its source (CameraControl.Core/Classes/WebServerModule.cs, CommandLineProcessor.cs):
    - "/?slc=<command>&param1=...&param2=..." answers with text. It is "OK" if there is nothing to tell, also for an empty list.
      Errors are answered with status 200 and the message as text.
    - "/?CMD=<command>" is for the windows of digiCamControl, whether it worked is not told. LiveViewWnd_Show starts the live view,
      All_Minimize hides the window. An error may open a dialog, then the request does not return until somebody closes it.
    - "/liveview.jpg" is the last picture of the live view, also long after it stopped. It is empty if there never was one.
    - "lastcaptured" is "-" from the trigger until the photo is stored, "?" if there was none yet, otherwise the name of the file.
    - the folder for a photo is read once it arrived from the camera (MainWindow.xaml.cs, PhotoCaptured), not when it was taken.
      It is the one of the user's session, so it is set back after each photo.
    - only IPv4: with "localhost" every request tries IPv6 first and takes 2 seconds longer.
"""

import logging
import math
import shutil
import time
import urllib.parse
from pathlib import Path
from uuid import uuid4

import requests

from ... import TMP_PATH
from ...utils.exceptions import CaptureFailed
from ..camera.driver import CameraDriver, DiscoveredCamera, JpegPicture, Mode, Picture
from ..camera.framerate import Framerate
from ..config.groups.cameras import GroupCameraDigicamcontrol

logger = logging.getLogger(__name__)


class DigicamcontrolClient:
    """Sends requests to the web server of digiCamControl"""

    TIMEOUT = 5.0
    PICTURE_TIMEOUT = 2.0

    def __init__(self, base_url: str, timeout: float = TIMEOUT):
        self._base_url = base_url.strip().rstrip("/")
        self._timeout = timeout
        self._session = requests.Session()

    def close(self):
        self._session.close()

    def cameras(self) -> list[str]:
        """serial numbers of the connected cameras, some have an empty one"""
        text = self.command("list", "cameras")

        return [] if text == "OK" else text.removesuffix("\n").split("\n")

    def command(self, command: str, param1: str = "", param2: str = "", timeout: float | None = None) -> str:
        # quoted here, because requests would send spaces as "+"
        query = f"slc={command}&param1={urllib.parse.quote(param1, safe='')}&param2={urllib.parse.quote(param2, safe='')}"
        text = self._get(f"/?{query}", timeout).text
        if text.lstrip().startswith("<"):  # the start page
            raise ConnectionError("digiCamControl ignores commands, please enable 'Allow interaction via webserver' in its settings")

        return text

    def window_command(self, command: str):
        try:
            self._get(f"/?CMD={command}")
        except requests.ReadTimeout:
            logger.warning(f"digiCamControl did not finish {command}, is there a message to confirm on its screen?")

    def live_view_picture(self) -> bytes:
        try:
            return self._get("/liveview.jpg", self.PICTURE_TIMEOUT).content
        except (requests.HTTPError, requests.ReadTimeout) as exc:
            logger.debug(f"no live view picture: {exc}")
            return b""

    def _get(self, path: str, timeout: float | None = None) -> requests.Response:
        response = self._session.get(f"{self._base_url}{path}", timeout=timeout or self._timeout)
        response.raise_for_status()
        # if not told, requests guesses the encoding from every answer and logs that each time
        response.encoding = response.encoding or "utf-8"

        return response


def _connected_cameras(url: str) -> list[str]:
    """serial numbers of the cameras of the digiCamControl at this address, none if it is not available"""
    client = DigicamcontrolClient(url, timeout=1.0)
    try:
        return client.cameras()
    except (requests.RequestException, ConnectionError) as exc:
        logger.info(f"digiCamControl is not available on {url}: {exc}")
        return []
    finally:
        client.close()


class DigicamcontrolDriver(CameraDriver):
    file_prefix = "digicamcontrol"
    # not every camera has a live view, so it runs only if asked for and never just because a photo was taken
    stream_for_stills = False
    capture_timeout = 20.0  # a photo may have to wait for the one before
    call_timeout = 30.0  # several requests are needed to take a photo or to start the live view

    PREVIEW_FRAMERATE = 10  # pictures requested per second
    LIVEVIEW_RESTART_AFTER = 5.0  # seconds without a new picture
    LIVEVIEW_GIVE_UP_AFTER = 9.0  # seconds without any picture, if there never was one. Shorter than stall_timeout
    PHOTO_TIMEOUT = 7.5  # seconds from the trigger until the photo is stored, and to wait for a late one before the next
    LATE_PHOTO_TIMEOUT = 30.0  # seconds from the trigger until a photo cannot arrive anymore, digiCamControl itself waits that long
    POLL_INTERVAL = 0.2

    def __init__(self, config: GroupCameraDigicamcontrol):
        super().__init__(
            orientation=config.orientation,
            idle_timeout=config.camera_standby_when_inactive_time if config.camera_standby_when_inactive else None,
        )
        self._config: GroupCameraDigicamcontrol = config

        self._client: DigicamcontrolClient | None = None
        self._framerate = Framerate()
        self._streaming = False
        self._had_live_view = False  # the camera delivered pictures before, so it has a live view
        self._last_data = b""
        self._requested_at = 0.0  # when the live view was asked for first
        self._waiting_since = 0.0  # for a new picture
        # folder of a photo given up on that may still arrive, and the time.monotonic it will not anymore
        self._pending_photo: tuple[Path, float] | None = None
        self._user_folder = ""  # where digiCamControl stored photos before we changed it
        self._folder_changed = False  # digiCamControl points to a folder of ours

    @classmethod
    def discover(cls) -> list[DiscoveredCamera]:
        """digiCamControl is asked at its default address only"""
        url = GroupCameraDigicamcontrol.model_fields["base_url"].default
        serials = _connected_cameras(url)

        return [DiscoveredCamera(value=url, label=f"digiCamControl: {', '.join(serials)} ({url})")] if serials else []

    def open(self):
        self._streaming = False
        self.stall_timeout = CameraDriver.stall_timeout
        self._client = DigicamcontrolClient(self._config.base_url)

        logger.info(f"cameras connected to digiCamControl: {self._check_camera()}")
        self._remove_late_files()
        if not self._pending_photo:  # in case it could not be done earlier
            self._restore_user_folder()

    def close(self):
        self._restore_user_folder()  # even if a photo is still on its way, it goes to the user then
        client, self._client = self._client, None
        streaming, self._streaming = self._streaming, False
        if client:
            try:
                if streaming:
                    client.window_command("LiveViewWnd_Hide")
            finally:
                client.close()

    def set_mode(self, mode: Mode):
        if mode is Mode.PREVIEW and not self._streaming:
            self.stall_timeout = CameraDriver.stall_timeout
            self._requested_at = time.monotonic()
            self._start_live_view()
        elif mode is Mode.STANDBY and self._streaming:
            self._stop_live_view()

    def read_preview(self, timeout: float) -> Picture | None:
        assert self._client

        self._settle_pending_photo()
        if self.stall_timeout == math.inf:  # given up
            time.sleep(self.POLL_INTERVAL)
            return None

        self._framerate.wait_until_fps(self.PREVIEW_FRAMERATE)
        self._framerate.add_frame()

        data = self._client.live_view_picture()
        now = time.monotonic()
        if data and data != self._last_data:
            self._last_data = data
            self._waiting_since = now
            self._had_live_view = True
            return JpegPicture(data)

        if not self._had_live_view and now - self._requested_at > self.LIVEVIEW_GIVE_UP_AFTER:
            # connecting again does not help, and photos work without live view. Tried again after the next standby.
            logger.warning("digiCamControl delivers no live view, does the camera support it?")
            self.stall_timeout = math.inf
        elif self._had_live_view and now - self._waiting_since > self.LIVEVIEW_RESTART_AFTER:
            self._check_camera()
            logger.warning("the live view stalled, requesting it again")
            self._stop_live_view()
            self._start_live_view()

        return None

    def capture_still(self, view: int) -> Picture:
        try:
            self._wait_for_pending_photo()
            return JpegPicture(self._take_photo_into_new_folder(), view=view)
        except CaptureFailed:
            self._check_camera()
            raise
        finally:
            self._waiting_since = time.monotonic()  # there is no live view during a photo

    def _wait_for_pending_photo(self):
        """
        A photo we gave up on is stored in whatever folder is set once it arrives. The folder must not be changed before,
        otherwise it would be taken for the next photo.
        """
        if not self._pending_photo:
            return

        folder, lost_after = self._pending_photo
        deadline = time.monotonic() + self.PHOTO_TIMEOUT

        while not self._jpeg_in(folder) and time.monotonic() < lost_after:
            if time.monotonic() > deadline:
                if any(folder.glob("*")):
                    raise CaptureFailed("no jpeg captured, shooting in raw-only mode?")
                raise CaptureFailed("digiCamControl has not stored the previous photo yet")
            time.sleep(self.POLL_INTERVAL)

        self._pending_photo = None

    def _take_photo_into_new_folder(self) -> bytes:
        self._remove_late_files()

        # a folder for each photo: whatever is stored there belongs to this photo and not to an earlier one.
        # Not made by tempfile, on Windows only the current user could write to it.
        folder = Path(TMP_PATH, f"{self.file_prefix}_{uuid4().hex}").resolve()
        folder.mkdir()
        try:
            return self._take_photo(folder)
        finally:
            if not self._pending_photo:  # otherwise it would be stored there
                self._restore_user_folder()
                shutil.rmtree(folder, ignore_errors=True)

    def _remove_late_files(self):
        """A file stored after its photo was returned, e.g. the RAW of RAW+JPEG, brings the folder back."""
        pending = self._pending_photo[0].name if self._pending_photo else None

        for folder in Path(TMP_PATH).glob(f"{self.file_prefix}_*/"):
            if folder.name != pending:
                shutil.rmtree(folder, ignore_errors=True)

    def _remember_user_folder(self):
        """never one of ours, which digiCamControl still has if the app was killed during a photo"""
        assert self._client
        folder = Path(self._client.command("get", "session.folder"))
        if folder.is_absolute() and not folder.name.startswith(f"{self.file_prefix}_"):  # an error would be a message
            self._user_folder = str(folder)

    def _restore_user_folder(self):
        """
        Otherwise photos taken by hand would be stored in our folder and removed with it.
        A RAW arriving from now on is stored in the folder of the user as well.
        """
        if not (self._client and self._folder_changed and self._user_folder):
            return

        try:
            response = self._client.command("set", "session.folder", self._user_folder)
        except (requests.RequestException, ConnectionError) as exc:
            response = str(exc)

        if response == "OK":
            self._folder_changed = False
        else:
            logger.warning(f"cannot set the folder of digiCamControl back to {self._user_folder}: {response}")

    def _settle_pending_photo(self):
        """a photo given up on arrived meanwhile or will not anymore, so our folder is not needed any longer"""
        if not self._pending_photo:
            return

        folder, lost_after = self._pending_photo
        if self._jpeg_in(folder) or time.monotonic() >= lost_after:
            self._pending_photo = None
            self._restore_user_folder()

    def _take_photo(self, folder: Path) -> bytes:
        assert self._client
        self._remember_user_folder()
        self._folder_changed = True
        response = self._client.command("set", "session.folder", str(folder))
        if response != "OK":
            raise CaptureFailed(f"digiCamControl did not accept the folder {folder}: {response}")

        # pending from the trigger on, until the photo is here or it is sure that there is none
        self._pending_photo = (folder, time.monotonic() + self.LATE_PHOTO_TIMEOUT)
        deadline = time.monotonic() + self.PHOTO_TIMEOUT
        try:
            response = self._client.command("capture", timeout=self.PHOTO_TIMEOUT)
        except requests.ReadTimeout as exc:
            raise CaptureFailed(f"digiCamControl did not take the photo within {self.PHOTO_TIMEOUT}s") from exc
        except requests.ConnectionError:
            self._pending_photo = None  # digiCamControl is gone, and its photo with it
            raise
        if response != "OK":  # e.g. no focus was found
            self._pending_photo = None
            raise CaptureFailed(f"digiCamControl could not take the photo: {response}")

        data = self._wait_for_jpeg(folder, deadline)
        self._pending_photo = None

        return data

    def _wait_for_jpeg(self, folder: Path, deadline: float) -> bytes:
        """The request to capture returns before the photo is transferred and stored. With RAW+JPEG there are two files in any order."""
        assert self._client
        previous = b""

        while True:
            stored = self._client.command("get", "lastcaptured")
            if stored not in ("-", "?"):
                jpeg = self._jpeg_in(folder)
                data = self._read(jpeg) if jpeg else b""
                # digiCamControl tells the last file only. If it is the RAW, the JPEG may be still written
                if jpeg and data and (jpeg.name == stored or data == previous):
                    return data
                previous = data

            if time.monotonic() > deadline:
                break
            time.sleep(self.POLL_INTERVAL)

        files = list(folder.iterdir())  # listed once, a file may arrive any moment
        if any(map(self._is_jpeg, files)):  # it may have arrived just now, after "lastcaptured" was asked
            raise CaptureFailed(f"digiCamControl had not finished storing the photo within {self.PHOTO_TIMEOUT}s")
        if files:
            raise CaptureFailed("no jpeg captured, shooting in raw-only mode?")
        raise CaptureFailed(f"digiCamControl stored no photo within {self.PHOTO_TIMEOUT}s")

    @staticmethod
    def _is_jpeg(file: Path) -> bool:
        return file.suffix.lower() in (".jpg", ".jpeg")

    def _jpeg_in(self, folder: Path) -> Path | None:
        return next(filter(self._is_jpeg, folder.glob("*")), None)

    @staticmethod
    def _read(file: Path) -> bytes:
        try:
            return file.read_bytes()
        except OSError as exc:  # Windows locks files in use
            logger.debug(f"cannot read {file} yet: {exc}")
            return b""

    def _check_camera(self) -> list[str]:
        """The web server answers without a camera as well"""
        assert self._client
        cameras = self._client.cameras()
        if not cameras:
            self._pending_photo = None  # lost with the camera
            raise ConnectionError("no camera is connected to digiCamControl")

        return cameras

    def _start_live_view(self):
        assert self._client
        self._last_data = self._client.live_view_picture()  # an old one, not to be shown
        self._streaming = True
        self._client.window_command("LiveViewWnd_Show")
        self._client.window_command("All_Minimize")
        self._waiting_since = time.monotonic()

    def _stop_live_view(self):
        assert self._client
        self._streaming = False
        self._client.window_command("LiveViewWnd_Hide")
