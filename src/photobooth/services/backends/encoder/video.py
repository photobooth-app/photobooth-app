import io
import logging
import time
from fractions import Fraction
from pathlib import Path
from threading import Event, Lock, current_thread
from typing import cast

import av
import av.codec.context
import av.logging
from PIL import Image, ImageOps

from ....appconfig import appconfig
from ....utils.exceptions import BackendNotRunning
from ....utils.helper import filename_str_time
from ....utils.stoppablethread import StoppableThread
from ..abstractbackend import AbstractBackend

logger = logging.getLogger(__name__)

# enables logging to the app's logging system, if not called, there is just nothing output at all and issues are hidden.
av.logging.set_level(av.logging.INFO)


class SoftwareVideoRecorder:
    """
    A standalone video recorder that:
    - runs in its own thread
    - pulls lores frames from the backend
    - writes them to ffmpeg
    - is controlled externally
    """

    ABORT_JOIN_TIMEOUT = 3.0  # max seconds to wait for the thread to end if the recording did not start

    def __init__(self, backend: AbstractBackend):
        self._backend = backend

        self._thread: StoppableThread | None = None
        self._output_filepath: Path | None = None
        self._lock = Lock()
        self._capture_started = Event()

    def start_recording(self, video_framerate: int, subdevice_index: int | None = None) -> Path:
        """
        Start recording. Returns the output filepath.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("cannot start two records at the same time!")

            output_filepath = Path("tmp", f"{filename_str_time()}_{self._backend.__class__.__name__}_video").with_suffix(".mp4")
            self._output_filepath = output_filepath
            self._capture_started.clear()

            thread = StoppableThread(
                name="SoftVideoRec",
                target=self._thread_fun,
                args=(video_framerate, subdevice_index, output_filepath),
                daemon=True,
            )
            self._thread = thread
            thread.start()

            # halt the thread requesting the recording until it actually started. this way we get more accurate duration videos.
            started = self._capture_started.wait(timeout=2)
            if not started:
                thread.stop()
                thread.join(timeout=self.ABORT_JOIN_TIMEOUT)
                self._thread = None
                self._output_filepath = None
                output_filepath.unlink(missing_ok=True)
                raise RuntimeError("the recording function did not start within timeout (2 seconds)")

        return output_filepath

    def stop_recording(self):
        with self._lock:
            if self._thread:
                self._thread.stop()
                self._thread.join()

            self._capture_started.clear()
            self._thread = None

    @staticmethod
    def _decode_frame(frame_bytes: bytes) -> Image.Image:
        with Image.open(io.BytesIO(frame_bytes)) as pil_img:
            transposed = ImageOps.exif_transpose(pil_img)
            return transposed.convert("RGB")

    def _thread_fun(self, video_framerate: int, subdevice_index: int | None, output_filepath: Path):
        thread = cast(StoppableThread, current_thread())

        logger.info("SoftwareVideoRecorder: start")

        try:
            first_bytes: bytes | None = None
            while not thread.stopped() and first_bytes is None:
                try:
                    first_bytes = self._backend.wait_for_lores_image(subdevice_index)
                except TimeoutError:
                    continue

            if thread.stopped() or first_bytes is None:
                return

            first_img = self._decode_frame(first_bytes)
            width = first_img.width - (first_img.width % 2)
            height = first_img.height - (first_img.height % 2)
            if width < 2 or height < 2:
                raise RuntimeError(f"Frame dimensions {first_img.size} are too small for video encoding")

            with av.open(output_filepath, mode="w", options={"movflags": "faststart"}) as container:
                stream = container.add_stream("h264", rate=video_framerate, options={})
                stream.codec_context.width = width
                stream.codec_context.height = height
                timebase_res = 90000  # 90000 is a default value in mp4/mjpeg
                stream.time_base = Fraction(1, timebase_res)
                stream.codec_context.time_base = Fraction(1, timebase_res)  # Critical to sync timebase for stream/codec!
                stream.codec_context.max_b_frames = 0
                stream.codec_context.options["tune"] = "zerolatency"  # Optional: faster encoding for real-time
                stream.codec_context.options["preset"] = "veryfast"
                stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO
                stream.codec_context.thread_count = 0
                stream.codec_context.bit_rate = appconfig.mediaprocessing.video_bitrate * 1000
                if appconfig.mediaprocessing.video_compatibility_mode:
                    stream.codec_context.pix_fmt = "yuv420p"

                got_sync_frame = False
                while not thread.stopped() and not got_sync_frame:
                    try:
                        self._backend.wait_for_lores_image(subdevice_index)
                        got_sync_frame = True
                    except TimeoutError:
                        continue

                if thread.stopped():
                    return

                start_wallclock = time.monotonic()
                last_pts = -1

                self._capture_started.set()

                while not thread.stopped():
                    try:
                        frame_bytes = self._backend.wait_for_lores_image(subdevice_index)
                    except TimeoutError:
                        logger.debug("SoftwareVideoRecorder: timeout waiting for lores frame, retrying")
                        continue
                    except BackendNotRunning:
                        logger.info("SoftwareVideoRecorder: backend stopped, finish recording")
                        break

                    now = time.monotonic()

                    pil_img = self._decode_frame(frame_bytes)
                    if pil_img.size != (width, height):
                        pil_img = pil_img.crop((0, 0, width, height))

                    video_frame: av.VideoFrame = av.VideoFrame.from_image(pil_img)
                    # Compute wallclock timestamp
                    pts_seconds = now - start_wallclock
                    pts = int(pts_seconds / stream.time_base)
                    if pts <= last_pts:
                        pts = last_pts + 1
                    last_pts = pts
                    video_frame.time_base = stream.time_base
                    video_frame.pts = pts

                    for packet in stream.encode(video_frame):
                        container.mux(packet)

                # Flush stream
                for packet in stream.encode():
                    container.mux(packet)

            logger.info("SoftwareVideoRecorder: finished")
        finally:
            if self._thread is thread:
                self._thread = None
