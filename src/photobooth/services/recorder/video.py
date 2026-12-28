import logging
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from threading import Event, Lock, current_thread
from typing import cast

import av
import av.codec.context
import av.logging

from ...appconfig import appconfig
from ...utils.exceptions import RecordingFailed
from ...utils.helper import filename_str_time
from ...utils.stoppablethread import StoppableThread
from ..camera.framehub import SourceFrame
from ..camera.framerate import FrameRateLimiter
from ..camera.video import prepare_video_frame
from .audio import AudioTrack, Microphone

logger = logging.getLogger(__name__)

# enables logging to the app's logging system, if not called, there is just nothing output at all and issues are hidden.
av.logging.set_level(av.logging.INFO)


class _RecorderThread(StoppableThread):
    error: Exception | None = None  # why the video is of no use, raised when the recording is stopped
    microphone: Microphone | None = None
    has_audio: bool = False
    release_camera: Callable[[], None] | None = None

    def stop_and_join(self, timeout: float):
        self.stop()
        self.join(timeout=timeout)
        if self.is_alive() and self.release_camera:
            self.release_camera()  # the worker may be stuck, allow a new recording


class SoftwareVideoRecorder:
    """
    A standalone video recorder that:
    - runs in its own thread
    - pulls lores frames from a camera
    - writes them to ffmpeg, together with the audio of the microphone if wanted
    - is controlled externally
    """

    START_TIMEOUT = 5.0  # a camera resting in the photo resolution may need to switch first
    ABORT_JOIN_TIMEOUT = 3.0  # max seconds to wait for the thread to end if the recording did not start
    STOP_JOIN_TIMEOUT = 20.0  # finishing the file takes a moment, but a call never returning must not hang the job
    MICROPHONE_TIMEOUT = 1.0  # max seconds to wait for the microphone before recording without audio

    def __init__(self, next_frame: Callable[[int | None], SourceFrame], name: str, reserve_camera: Callable[[], Callable[[], None]] | None = None):
        """next_frame(after) returns a frame newer than the seq given, or the next one if None."""
        self._next_frame = next_frame
        self._reserve_camera = reserve_camera
        self._name = name

        self._thread: _RecorderThread | None = None
        self._output_filepath: Path | None = None
        self._lock = Lock()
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
            started = Event()

            thread = _RecorderThread(
                name="SoftVideoRec",
                target=self._thread_fun,
                args=(video_framerate, output_filepath, audio_delay, started),
                daemon=True,
            )
            thread.microphone = self._microphone_for_recording(with_audio)
            try:
                if self._reserve_camera:
                    thread.release_camera = self._reserve_camera()
                thread.start()
            except Exception:
                if thread.release_camera:
                    thread.release_camera()
                if thread.microphone:
                    thread.microphone.close()
                raise
            self._thread = thread

            # halt the thread requesting the recording until it actually started. this way we get more accurate duration videos.
            if not started.wait(timeout=self.START_TIMEOUT):
                thread.stop_and_join(self.ABORT_JOIN_TIMEOUT)
                if thread.microphone:
                    thread.microphone.close()
                self._thread = None
                self._output_filepath = None
                output_filepath.unlink(missing_ok=True)
                raise RuntimeError(f"the recording function did not start within timeout ({self.START_TIMEOUT}s)") from thread.error

        return output_filepath

    def stop_recording(self) -> bool:
        """Stop and finish the video. Returns True if it has audio. Raises RecordingFailed if the video is of no use."""
        with self._lock:
            thread, self._thread = self._thread, None

            if thread is None:
                return False

            thread.stop_and_join(self.STOP_JOIN_TIMEOUT)

            if thread.is_alive():
                if thread.microphone:
                    thread.microphone.close()
                raise RecordingFailed(f"the recorder did not finish the video within {self.STOP_JOIN_TIMEOUT}s")

            if thread.error:
                raise RecordingFailed(f"recording the video failed: {thread.error!r}") from thread.error

            return thread.has_audio

    def _startup_frame(self, thread: _RecorderThread, after: int | None) -> SourceFrame | None:
        """Only retry timeouts while the camera is waking up."""
        while not thread.stopped():
            try:
                frame = self._next_frame(after)
            except TimeoutError:
                continue
            return None if thread.stopped() else frame
        return None

    def _start_stream(
        self, thread: _RecorderThread, container: av.container.OutputContainer, video_framerate: int
    ) -> tuple[av.VideoStream, int, float] | None:
        first = self._startup_frame(thread, None)
        if first is None:
            return None

        image = prepare_video_frame(first.picture.to_video_frame(), first.orientation)
        stream = container.add_stream("h264", rate=video_framerate, options={})
        stream.codec_context.width = image.width
        stream.codec_context.height = image.height
        timebase_res = 90000  # 90000 is a default value in mp4/mjpeg
        stream.time_base = Fraction(1, timebase_res)
        stream.codec_context.time_base = Fraction(1, timebase_res)  # Critical to sync timebase for stream/codec!
        stream.codec_context.max_b_frames = 0
        stream.codec_context.options["tune"] = "zerolatency"  # Optional: faster encoding for real-time
        stream.codec_context.options["preset"] = "superfast"
        stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO
        stream.codec_context.thread_count = 0
        stream.codec_context.bit_rate = appconfig.mediaprocessing.video_bitrate * 1000
        if appconfig.mediaprocessing.video_compatibility_mode:
            stream.codec_context.pix_fmt = "yuv420p"

        # Synchronize only after setup. Neither startup picture is needed by the recording loop.
        sync = self._startup_frame(thread, first.seq)
        if sync is None:
            return None
        return stream, sync.seq, sync.timestamp

    def _thread_fun(self, video_framerate: int, output_filepath: Path, audio_delay: float, started: Event):
        thread = cast(_RecorderThread, current_thread())

        logger.info("SoftwareVideoRecorder: start")

        try:
            with av.open(output_filepath, mode="w", options={"movflags": "faststart"}) as container:
                startup = self._start_stream(thread, container, video_framerate)
                if startup is None:
                    return

                stream, last_seq, start_timestamp = startup
                width, height = stream.codec_context.width, stream.codec_context.height
                limiter = FrameRateLimiter(video_framerate)
                last_pts = -1
                video_end = 0.0  # seconds

                audio: AudioTrack | None = None
                if thread.microphone:
                    audio = AudioTrack(container, thread.microphone, since=start_timestamp - audio_delay)

                started.set()

                while not thread.stopped():
                    # no picture within the timeout or a stopped camera end the recording: the video would be of no use
                    frame = self._next_frame(last_seq)
                    last_seq = frame.seq

                    if not limiter.should_process_frame(round(frame.timestamp * 1_000_000_000)):
                        continue

                    video_frame = prepare_video_frame(frame.picture.to_video_frame(), frame.orientation)
                    if (video_frame.width, video_frame.height) != (width, height):
                        video_frame = video_frame.reformat(width=width, height=height)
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
            if thread.release_camera:
                thread.release_camera()
            if thread.microphone:
                thread.microphone.close()
