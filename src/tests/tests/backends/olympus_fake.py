"""
Stands in for a wifi Olympus camera: the HTTP commands used by the app and the live view sent as RTP over UDP.
Written after the olympuswifi library, not after a real camera.
"""

import io
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from PIL import Image

COMMANDLIST = """<?xml version="1.0"?>
<oishare>
<version>1.0</version>
<cgi name="get_caminfo"><http_method type="get"/></cgi>
<cgi name="get_camprop"><http_method type="get">
<cmd1 name="com"><param1 name="desc"><cmd2 name="propname"><param2 name="desclist"/></cmd2></param1></cmd1>
</http_method></cgi>
<cgi name="switch_cammode"><http_method type="get">
<cmd1 name="mode">
<param1 name="rec"><cmd2 name="lvqty"><param2 name="0320x0240"/><param2 name="0640x0480"/></cmd2></param1>
<param1 name="play"/>
<param1 name="shutter"/>
</cmd1>
</http_method></cgi>
<cgi name="exec_takemisc"><http_method type="get">
<cmd1 name="com"><param1 name="startliveview"><cmd2 name="port"><param2/></cmd2></param1><param1 name="stopliveview"/></cmd1>
</http_method></cgi>
<cgi name="exec_shutter"><http_method type="get">
<cmd1 name="com"><param1 name="1st2ndpush"/><param1 name="2nd1strelease"/></cmd1>
</http_method></cgi>
<cgi name="get_imglist"><http_method type="get"><cmd1 name="DIR"><param1/></cmd1></http_method></cgi>
</oishare>"""


def jpeg(color: str) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (640, 480), color).save(buffer, "JPEG")
    return buffer.getvalue()


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("", 0))
        return sock.getsockname()[1]


class FakeOlympus:
    """use as context manager, then connect to .address"""

    def __init__(self, port: int = 0):
        self.commands: list[str] = []  # e.g. "exec_takemisc startliveview"
        self.images = ["P0000001.JPG"]
        self.photo = jpeg("green")

        # to provoke failures
        self.refuse: dict[str, int] = {}  # command -> number of requests answered with an error
        self.takes_photos = True
        self.download_status = 200
        self.send_frames = True

        self._streaming_to: int | None = None
        self._stop = threading.Event()
        self._server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.address = f"127.0.0.1:{self._server.server_address[1]}"

    def __enter__(self):
        self._threads = [
            threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True),
            threading.Thread(target=self._stream, daemon=True),
        ]
        for thread in self._threads:
            thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._server.shutdown()
        self._server.server_close()
        for thread in self._threads:
            thread.join()

    @property
    def streaming(self) -> bool:
        return self._streaming_to is not None

    def _stream(self):
        frame = jpeg("blue")
        sequence = 0

        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            while not self._stop.wait(0.03):
                port = self._streaming_to
                if port is None or not self.send_frames:
                    continue

                parts = [frame[i : i + 1400] for i in range(0, len(frame), 1400)]
                for index, part in enumerate(parts):
                    sequence = (sequence + 1) % 65536
                    marker = 0x80 if index == len(parts) - 1 else 0
                    sock.sendto(struct.pack("!BBHII", 0x80, marker | 96, sequence, 0, 0) + part, ("127.0.0.1", port))

    def _answer(self, path: str, args: dict[str, str]) -> tuple[int, str, bytes]:
        if path.startswith("/DCIM/"):
            return self.download_status, "image/jpeg", self.photo

        command = path.removeprefix("/").removesuffix(".cgi")
        self.commands.append(f"{command} {args.get('com', args.get('mode', ''))}".strip())

        key = self.commands[-1]
        if self.refuse.get(key, 0) > 0:
            self.refuse[key] -= 1
            return 500, "text/xml", b"<error><errorcode>1001</errorcode></error>"

        body = "<response/>"
        if command == "get_commandlist":
            body = COMMANDLIST
        elif command == "get_caminfo":
            body = "<caminfo><model>Fake</model></caminfo>"
        elif command == "get_camprop":
            body = "<desclist/>"
        elif key == "exec_takemisc startliveview":
            self._streaming_to = int(args["port"])
        elif key == "exec_takemisc stopliveview":
            self._streaming_to = None
        elif key == "exec_shutter 2nd1strelease" and self.takes_photos:
            self.images.append(f"P{len(self.images) + 1:07}.JPG")
        elif command == "get_imglist":
            # folder, name, size, attributes, date, time
            date = (2026 - 1980) << 9 | 12 << 5 | 24
            body = "VER_100\r\n" + "".join(f"/DCIM,{name},{len(self.photo)},0,{date},{int(time.time()) % 30000}\r\n" for name in self.images)
            return 200, "text/plain", body.encode()

        return 200, "text/xml", body.encode()

    def _handler(self):
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                url = urlparse(self.path)
                status, content_type, body = fake._answer(url.path, {key: values[0] for key, values in parse_qs(url.query).items()})
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        return Handler
