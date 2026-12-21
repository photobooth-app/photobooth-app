import io
import logging
import time
from fractions import Fraction
from pathlib import Path
from threading import Event, Lock

import av
import av.codec.context
import av.logging
from PIL import Image

from ....appconfig import appconfig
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
            if self._thread is not None:
                raise RuntimeError("cannot start two records at the same time!")

            self._output_filepath = Path("tmp", f"{filename_str_time()}_{self._backend.__class__.__name__}_video").with_suffix(".mp4")
            self._capture_started.clear()

            self._thread = StoppableThread(name="SoftVideoRec", target=self._thread_fun, args=(video_framerate, subdevice_index), daemon=True)
            self._thread.start()

            # halt the thread requesting the recording until it actually started. this way we get more accurate duration videos.
            started = self._capture_started.wait(timeout=2)
            if not started:
                raise RuntimeError("the recording function did not start within timeout (2 seconds)")

        return self._output_filepath

    def stop_recording(self):
        with self._lock:
            if self._thread:
                self._thread.stop()
                self._thread.join()

            self._capture_started.clear()
            self._thread = None

    def _thread_fun(self, video_framerate: int, subdevice_index: int | None):
        assert self._thread
        assert self._output_filepath is not None

        logger.info("SoftwareVideoRecorder: start")

        frame_bytes = self._backend.wait_for_lores_image(subdevice_index)
        width, height = Image.open(io.BytesIO(frame_bytes)).size

        with av.open(self._output_filepath, mode="w", options={"movflags": "faststart"}) as container:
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

            self._backend.wait_for_lores_image(subdevice_index)
            start_wallclock = time.monotonic()

            self._capture_started.set()

            while not self._thread.stopped():
                frame_bytes = self._backend.wait_for_lores_image(subdevice_index)
                now = time.monotonic()

                pil_img = Image.open(io.BytesIO(frame_bytes))
                video_frame: av.VideoFrame = av.VideoFrame.from_image(pil_img)
                # Compute wallclock timestamp
                pts_seconds = now - start_wallclock
                video_frame.time_base = stream.time_base
                video_frame.pts = int(pts_seconds / stream.time_base)

                for packet in stream.encode(video_frame):
                    container.mux(packet)

            # Flush stream
            for packet in stream.encode():
                container.mux(packet)

        logger.info("SoftwareVideoRecorder: finished")
