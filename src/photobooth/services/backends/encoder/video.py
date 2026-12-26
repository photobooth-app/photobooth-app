import io
import logging
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from threading import Event, Lock, current_thread
from typing import cast

import av
import av.codec.context
import av.logging
from PIL import Image, ImageOps

from ....appconfig import appconfig
from ....utils.exceptions import RecordingFailed
from ....utils.helper import filename_str_time
from ....utils.stoppablethread import StoppableThread
from ...camera.framehub import Frame
from .audio import AudioTrack, Microphone

logger = logging.getLogger(__name__)

# enables logging to the app's logging system, if not called, there is just nothing output at all and issues are hidden.
av.logging.set_level(av.logging.INFO)


class _RecorderThread(StoppableThread):
    error: Exception | None = None  # why the video is of no use, raised when the recording is stopped
    microphone: Microphone | None = None
    has_audio: bool = False


class SoftwareVideoRecorder:
    """
    A standalone video recorder that:
    - runs in its own thread
    - pulls lores frames from a camera
    - writes them to ffmpeg, together with the audio of the microphone if wanted
    - is controlled externally
    """

    ABORT_JOIN_TIMEOUT = 3.0  # max seconds to wait for the thread to end if the recording did not start
    STOP_JOIN_TIMEOUT = 20.0  # finishing the file takes a moment, but a call never returning must not hang the job
    MICROPHONE_TIMEOUT = 1.0  # max seconds to wait for the microphone before recording without audio

    def __init__(self, next_frame: Callable[[int | None], Frame], name: str):
        """next_frame(after) returns a frame newer than the seq given, or the next one if None."""
        self._next_frame = next_frame
        self._name = name

        self._thread: _RecorderThread | None = None
        self._output_filepath: Path | None = None
        self._lock = Lock()
        self._capture_started = Event()
        self._microphone: Microphone | None = None  # opened ahead of the next recording

    def prepare_audio(self):
        """Open the microphone ahead of a recording with audio, which takes a moment. Does not block."""
        with self._lock:
            if self._microphone is None:
                self._microphone = Microphone()

    def release_microphone(self):
        """Close a microphone opened ahead, if no recording follows."""
        with self._lock:
            microphone, self._microphone = self._microphone, None

            if microphone:
                microphone.close()

    def _microphone_for_recording(self, with_audio: bool) -> Microphone | None:
        microphone, self._microphone = self._microphone, None

        if not with_audio:
            if microphone:
                microphone.close()
            return None

        microphone = microphone or Microphone()
        if microphone.wait_ready(self.MICROPHONE_TIMEOUT):
            return microphone

        logger.warning("no audio from the microphone, the video is recorded without")
        microphone.close()
        return None

    def start_recording(self, video_framerate: int, with_audio: bool = False, audio_delay: float = 0.0) -> Path:
        """
        Start recording. Returns the output filepath.
        audio_delay: seconds the audio is shifted back, to match a camera delivering its pictures late.
        """
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise RuntimeError("cannot start two records at the same time!")

            output_filepath = Path("tmp", f"{filename_str_time()}_{self._name}_video").with_suffix(".mp4")
            self._output_filepath = output_filepath
            self._capture_started.clear()

            thread = _RecorderThread(
                name="SoftVideoRec",
                target=self._thread_fun,
                args=(video_framerate, output_filepath, audio_delay),
                daemon=True,
            )
            thread.microphone = self._microphone_for_recording(with_audio)
            self._thread = thread
            thread.start()

            # halt the thread requesting the recording until it actually started. this way we get more accurate duration videos.
            started = self._capture_started.wait(timeout=2)
            if not started:
                thread.stop()
                thread.join(timeout=self.ABORT_JOIN_TIMEOUT)
                if thread.microphone:
                    thread.microphone.close()
                self._thread = None
                self._output_filepath = None
                output_filepath.unlink(missing_ok=True)
                raise RuntimeError("the recording function did not start within timeout (2 seconds)") from thread.error

        return output_filepath

    def stop_recording(self) -> bool:
        """Stop and finish the video. Returns True if it has audio. Raises RecordingFailed if the video is of no use."""
        with self._lock:
            thread, self._thread = self._thread, None
            self._capture_started.clear()

            if thread is None:
                return False

            thread.stop()
            thread.join(timeout=self.STOP_JOIN_TIMEOUT)

            if thread.is_alive():
                if thread.microphone:
                    thread.microphone.close()
                raise RecordingFailed(f"the recorder did not finish the video within {self.STOP_JOIN_TIMEOUT}s")

            if thread.error:
                raise RecordingFailed(f"recording the video failed: {thread.error!r}") from thread.error

            return thread.has_audio

    @staticmethod
    def _decode_frame(frame_bytes: bytes) -> Image.Image:
        with Image.open(io.BytesIO(frame_bytes)) as pil_img:
            transposed = ImageOps.exif_transpose(pil_img)
            return transposed.convert("RGB")

    def _thread_fun(self, video_framerate: int, output_filepath: Path, audio_delay: float):
        thread = cast(_RecorderThread, current_thread())

        logger.info("SoftwareVideoRecorder: start")

        try:
            first_frame: Frame | None = None
            while not thread.stopped() and first_frame is None:
                try:
                    first_frame = self._next_frame(None)
                except TimeoutError:
                    continue

            if thread.stopped() or first_frame is None:
                return

            first_img = self._decode_frame(first_frame.data)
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

                sync_frame: Frame | None = None
                while not thread.stopped() and sync_frame is None:
                    try:
                        sync_frame = self._next_frame(first_frame.seq)
                    except TimeoutError:
                        continue

                if thread.stopped() or sync_frame is None:
                    return

                # timestamps of capture, so the video is not affected by the time converting the frames took
                start_timestamp = sync_frame.timestamp
                last_seq = sync_frame.seq
                last_pts = -1
                video_end = 0.0  # seconds

                audio: AudioTrack | None = None
                if thread.microphone:
                    audio = AudioTrack(container, thread.microphone, since=start_timestamp - audio_delay)

                self._capture_started.set()

                while not thread.stopped():
                    # no picture within the timeout or a stopped camera end the recording: the video would be of no use
                    frame = self._next_frame(last_seq)
                    last_seq = frame.seq

                    pil_img = self._decode_frame(frame.data)
                    if pil_img.size != (width, height):
                        pil_img = pil_img.crop((0, 0, width, height))

                    video_frame: av.VideoFrame = av.VideoFrame.from_image(pil_img)
                    pts_seconds = frame.timestamp - start_timestamp
                    pts = int(pts_seconds / stream.time_base)
                    if pts <= last_pts:
                        pts = last_pts + 1
                    last_pts = pts
                    video_frame.time_base = stream.time_base
                    video_frame.pts = pts

                    for packet in stream.encode(video_frame):
                        container.mux(packet)

                    video_end = pts_seconds + 1 / video_framerate
                    if audio:
                        audio.write(video_end)

                # Flush stream
                for packet in stream.encode():
                    container.mux(packet)

                if audio:
                    audio.finish(video_end)
                    thread.has_audio = audio.has_audio

            logger.info("SoftwareVideoRecorder: finished")
        except Exception as exc:
            thread.error = exc
            logger.error(f"SoftwareVideoRecorder: recording failed: {exc!r}", exc_info=exc)
        finally:
            if thread.microphone:
                thread.microphone.close()
