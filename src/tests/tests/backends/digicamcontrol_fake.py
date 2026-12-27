"""
Stands in for the web server of digiCamControl on Windows.
Written after its source code (WebServerModule.cs, CommandLineProcessor.cs), not after a running one.
"""

import io
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from PIL import Image


def jpeg(color: str | tuple[int, int, int], size: tuple[int, int] = (64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, "JPEG")
    return buffer.getvalue()


class FakeDigicamcontrol:
    """use as context manager, then connect to .url"""

    def __init__(self):
        self.requests: list[str] = []  # slc and CMD, e.g. "capture" or "LiveViewWnd_Show"
        self._user_folder = tempfile.TemporaryDirectory()
        self.user_folder = Path(self._user_folder.name)  # where the user's session stores its photos
        self.folder = self.user_folder
        self.refused_folder: Path | None = None  # setting it is answered with an error
        self.last_captured = "?"
        self.live_view_picture = b""  # kept when the live view stops, as the real one does
        self.window_open = False
        self.streaming = False

        # to provoke failures
        self.cameras = ["1234567"]
        self.allow_actions = True
        self.has_live_view = True
        self.capture_error = ""
        self.files = [("DSC_0001.JPG", jpeg("green", (640, 480)))]  # stored in this order for each photo
        self.transfer_time = 0.05  # for each file
        self.tells_last_captured = True  # False: the file is stored, but "lastcaptured" stays "-"
        self.live_view_survives_photo = True
        self.window_command_time = 0.0

        self._frames = 0
        self._transfers: list[threading.Thread] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                url = urlparse(self.path)
                body = fake.answer(url.path, {key: values[0] for key, values in parse_qs(url.query, keep_blank_values=True).items()})
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self._server.server_port}"

    def __enter__(self):
        threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        return self

    def __exit__(self, *args):
        self._server.shutdown()
        self._server.server_close()
        for transfer in self._transfers:  # a file still on its way must not show up during the next test
            transfer.join()
        self._user_folder.cleanup()

    def answer(self, path: str, query: dict[str, str]) -> bytes:
        if path == "/liveview.jpg":
            if self.streaming:
                self._frames += 1
                self.live_view_picture = jpeg((self._frames * 40 % 256, self._frames // 6 % 256, 0))
            return self.live_view_picture

        if command := query.get("CMD"):
            self.requests.append(command)
            self._window_command(command)

        if self.allow_actions and (command := query.get("slc")):
            self.requests.append(command)
            return (self._command(command, query["param1"], query["param2"]) or "OK").encode()

        return b"<!DOCTYPE html><html></html>"

    def _window_command(self, command: str):
        time.sleep(self.window_command_time)
        if command == "LiveViewWnd_Show" and not self.window_open:  # an open window is only brought to the front
            self.window_open = True
            self.streaming = self.has_live_view and bool(self.cameras)
        elif command == "LiveViewWnd_Hide":
            self.window_open = self.streaming = False

    def _command(self, command: str, param1: str, param2: str) -> str:
        if (command, param1) == ("list", "cameras"):
            return "".join(f"{serial}\n" for serial in self.cameras)
        if (command, param1) == ("get", "lastcaptured"):
            return self.last_captured
        if (command, param1) == ("get", "session.folder"):
            return str(self.folder)
        if (command, param1) == ("set", "session.folder"):
            if Path(param2) == self.refused_folder:
                return "Could not set the folder"
            self.folder = Path(param2)
            return ""
        if command == "capture":
            self.last_captured = "-"
            self.streaming = self.streaming and self.live_view_survives_photo
            if self.capture_error:
                return self.capture_error
            if self.cameras:
                transfer = threading.Thread(target=self._transfer, args=(self.files, self.transfer_time), daemon=True)
                self._transfers.append(transfer)
                transfer.start()
            return ""

        return f"Unknow parameter {command}"

    def _transfer(self, files: list[tuple[str, bytes]], transfer_time: float):
        for name, data in files:
            time.sleep(transfer_time)
            # like the real one, the folder is read once the file arrived from the camera, not when it was taken
            folder = self.folder
            folder.mkdir(exist_ok=True)
            (folder / name).write_bytes(data)
            if self.tells_last_captured:
                self.last_captured = name
