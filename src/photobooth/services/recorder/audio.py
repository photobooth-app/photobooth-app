"""Audio for videos, recorded from the default microphone of the system.

Audio is optional: without PortAudio or a microphone the video is recorded silent, so the microphone never raises.
"""

import logging
import subprocess
import sys
import threading
import time
from fractions import Fraction

import av
import av.container
import numpy as np

logger = logging.getLogger(__name__)

# only one take at a time may use PortAudio: it is restarted before each, which would pull away the stream of another
_portaudio = threading.Lock()


def _default_source_is_a_microphone() -> bool:
    """PipeWire records what the booth plays, if there is no microphone. PortAudio cannot tell the two apart."""
    try:
        result = subprocess.run(["wpctl", "inspect", "@DEFAULT_AUDIO_SOURCE@"], capture_output=True, text=True, timeout=1)
    except (OSError, subprocess.TimeoutExpired):
        return True  # no WirePlumber, there is no way to tell

    return 'media.class = "Audio/Sink"' not in result.stdout


class Microphone:
    """One take of the default microphone. It is opened in the background as soon as the object is created."""

    RATE = 48000

    def __init__(self):
        self.rate = self.RATE
        self._pcm = bytearray()  # mono int16, without gaps
        self._start = 0.0  # time of capture of the first sample, clock of time.monotonic()
        self._answered = threading.Event()  # set with the first samples, or once it is clear there will be none
        self._close = threading.Event()

        threading.Thread(name="microphone", target=self._run, daemon=True).start()

    def wait_ready(self, timeout: float) -> bool:
        """True once samples arrive."""
        return self._answered.wait(timeout) and bool(self._pcm)

    def close(self):
        """does not block"""
        self._close.set()

    @property
    def recorded_until(self) -> float:
        """time of capture of the newest sample, clock of time.monotonic()"""
        return self._start + len(self._pcm) / 2 / self.rate

    def read(self, since: float, first: int, end: int) -> np.ndarray:
        """Samples first..end counted from the time since. Silence where nothing was recorded."""
        offset = round((since - self._start) * self.rate)
        samples = np.zeros(end - first, np.int16)
        recorded = np.frombuffer(bytes(self._pcm[max(offset + first, 0) * 2 : max(offset + end, 0) * 2]), np.int16)
        samples[max(-offset - first, 0) :][: len(recorded)] = recorded

        return samples

    def _run(self):
        try:
            with _portaudio:
                if not self._close.is_set():
                    self._record()
        except Exception as exc:
            logger.warning(f"cannot record the microphone: {exc}")
        finally:
            self._answered.set()

    def _record(self):
        import sounddevice  # PortAudio is a system library on Linux, it may be missing

        # PortAudio lists the devices once. Restarted, it finds a microphone plugged in since.
        if sounddevice._initialized:  # not if the last restart failed, for example without audio server
            sounddevice._terminate()
        sounddevice._initialize()

        if sys.platform == "linux" and not _default_source_is_a_microphone():
            raise RuntimeError("the system has no microphone, its default audio source is an output")

        try:
            stream = self._open(sounddevice, self.RATE)
        except sounddevice.PortAudioError:
            stream = self._open(sounddevice, int(sounddevice.query_devices(kind="input")["default_samplerate"]))

        with stream:
            self._close.wait()

    def _open(self, sounddevice, rate: int):
        self.rate = rate
        return sounddevice.InputStream(samplerate=rate, channels=1, dtype="int16", callback=self._on_block)

    def _on_block(self, indata: np.ndarray, frames: int, time_info, status):
        # PortAudio may have a clock of its own, but the age of the block is the same on every clock
        age = time_info.currentTime - time_info.inputBufferAdcTime
        if not 0 <= age < 1:  # not every host API tells
            age = frames / self.rate
        captured = time.monotonic() - age

        if not self._pcm:
            self._start = captured
        elif (lost := captured - self.recorded_until) > 0.1:  # the block does not follow the one before
            self._pcm += bytes(2 * int(lost * self.rate))

        self._pcm += indata[:, 0].tobytes()
        self._answered.set()


class AudioTrack:
    """The audio of a video, written in step with its pictures."""

    BIT_RATE = 96_000
    LATE_SAMPLES_TIMEOUT = 1.0  # seconds to wait at the end for samples still on their way

    def __init__(self, container: av.container.OutputContainer, microphone: Microphone, since: float):
        """since is the time of capture that belongs to the begin of the video. Create before anything is written."""
        self._container = container
        self._microphone = microphone
        self._since = since
        self._written = 0  # samples
        # AAC goes up to 96 kHz only, the encoder converts what a faster microphone delivers
        self._stream = container.add_stream("aac", rate=Microphone.RATE, layout="mono")
        self._stream.codec_context.bit_rate = self.BIT_RATE
        self.has_audio = False  # digital silence does not count: a muted microphone or a missing permission

    def write(self, duration: float):
        """what is recorded for the first duration seconds of the video and not written yet"""
        recorded = round((self._microphone.recorded_until - self._since) * self._microphone.rate)
        self._write_until(min(round(duration * self._microphone.rate), recorded))

    def finish(self, duration: float):
        """complete the track to the length of the video, with silence if the microphone does not deliver anymore"""
        deadline = time.monotonic() + self.LATE_SAMPLES_TIMEOUT
        while self._microphone.recorded_until < self._since + duration and time.monotonic() < deadline:
            time.sleep(0.01)

        self._write_until(round(duration * self._microphone.rate))
        self._container.mux(self._stream.encode(None))

    def _write_until(self, end: int):
        if end <= self._written:
            return

        samples = self._microphone.read(self._since, self._written, end)
        frame = av.AudioFrame.from_ndarray(samples.reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = self._microphone.rate
        frame.time_base = Fraction(1, self._microphone.rate)
        frame.pts = self._written

        self._written = end
        self.has_audio = self.has_audio or bool(samples.any())
        self._container.mux(self._stream.encode(frame))
