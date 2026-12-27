import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import av
import numpy as np
import pytest

from photobooth.appconfig import appconfig
from photobooth.services.processor import video as video_module
from photobooth.services.processor.video import JobModelVideo
from photobooth.services.recorder import audio
from photobooth.services.recorder.video import SoftwareVideoRecorder
from photobooth.utils.media_resizer import resize_mp4

from ..util import FakeSounddevice, frame_source, get_jpeg


@pytest.fixture(autouse=True)
def _in_tmp_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "tmp").mkdir()
    monkeypatch.chdir(tmp_path)


@pytest.fixture
def sounddevice(monkeypatch: pytest.MonkeyPatch) -> FakeSounddevice:
    fake = FakeSounddevice()
    monkeypatch.setitem(sys.modules, "sounddevice", fake)
    monkeypatch.setattr(audio, "_default_source_is_a_microphone", lambda: True)
    return fake


@pytest.fixture
def jpeg() -> bytes:
    return get_jpeg((64, 48)).getvalue()


class Camera:
    def __init__(self, jpeg: bytes):
        self.timestamps: list[float] = []
        self._source = frame_source(lambda: time.sleep(0.02) or jpeg)

    def next_frame(self, after: int | None):
        frame = self._source(after)
        self.timestamps.append(frame.timestamp)
        return frame


def audio_of(path: Path) -> tuple[float, float | None]:
    """duration of the audio track and the time the tone starts, both in seconds"""
    with av.open(path) as container:
        stream = container.streams.audio[0]
        assert stream.codec_context.name == "aac"
        duration, onset = 0.0, None
        for frame in container.decode(stream):
            assert frame.time is not None
            duration = frame.time + frame.samples / frame.sample_rate
            loud = np.flatnonzero(np.abs(frame.to_ndarray()[0]) > 0.05)
            if onset is None and loud.size:
                onset = frame.time + loud[0] / frame.sample_rate

        return duration, onset


def video_duration_of(path: Path) -> float:
    with av.open(path) as container:
        stream = container.streams.video[0]
        assert stream.duration and stream.time_base
        return float(stream.duration * stream.time_base)


def record(recorder: SoftwareVideoRecorder, seconds: float, **kwargs) -> tuple[Path, bool]:
    path = recorder.start_recording(video_framerate=15, **kwargs)
    time.sleep(seconds)
    return path, recorder.stop_recording()


@pytest.mark.parametrize("delay", [-0.2, 0.0, 0.2])
def test_audio_is_in_step_with_the_pictures(sounddevice: FakeSounddevice, jpeg: bytes, delay: float):
    camera = Camera(jpeg)
    recorder = SoftwareVideoRecorder(camera.next_frame, "MockCamera")
    sounddevice.tone_from = float("inf")
    recorder.prepare_audio()
    time.sleep(0.3)

    path = recorder.start_recording(video_framerate=15, with_audio=True, audio_delay=delay)
    time.sleep(0.4)
    sounddevice.tone_from = time.monotonic()
    time.sleep(0.6)
    assert recorder.stop_recording() is True

    duration, onset = audio_of(path)
    start = camera.timestamps[1]  # the first frame only tells the size
    assert onset == pytest.approx(sounddevice.tone_from - start + delay, abs=0.07)  # slow test machines stall
    assert duration == pytest.approx(video_duration_of(path), abs=0.1)


def test_portaudio_is_available():
    """Linux needs the system library, the wheels for Windows and macOS bring their own."""
    try:
        import sounddevice  # noqa: F401
    except Exception as exc:
        # loading the library worked, but it cannot start without an audio server, as on the Linux CI runners
        assert type(exc).__name__ == "PortAudioError", exc


def test_microphone_works_again_once_the_audio_server_is_back(sounddevice: FakeSounddevice, jpeg: bytes):
    recorder = SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera")
    sounddevice.server_runs = False
    assert_silent_video(*record(recorder, 0.3, with_audio=True))

    sounddevice.server_runs = True

    assert record(recorder, 0.3, with_audio=True)[1] is True


def test_digital_silence_counts_as_no_audio(sounddevice: FakeSounddevice, jpeg: bytes):
    sounddevice.tone_from = float("inf")

    path, has_audio = record(SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera"), 0.3, with_audio=True)

    assert has_audio is False
    assert audio_of(path)[1] is None


def test_microphone_that_stops_delivering_is_filled_with_silence(sounddevice: FakeSounddevice, jpeg: bytes):
    recorder = SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera")
    path = recorder.start_recording(video_framerate=15, with_audio=True)
    time.sleep(0.3)
    sounddevice.delivers = False  # unplugged
    time.sleep(0.6)
    assert recorder.stop_recording() is True

    assert audio_of(path)[0] == pytest.approx(video_duration_of(path), abs=0.1)


@pytest.mark.parametrize("rate", [44100, 192000])  # AAC goes up to 96000 only
def test_other_sample_rate_if_the_microphone_refuses_48000(sounddevice: FakeSounddevice, jpeg: bytes, rate: int):
    sounddevice.supported_rates = {rate}
    sounddevice.default_rate = rate

    path, has_audio = record(SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera"), 0.3, with_audio=True)

    assert has_audio is True
    assert audio_of(path)[0] == pytest.approx(video_duration_of(path), abs=0.1)
    with av.open(path) as container:
        assert container.streams.audio[0].codec_context.sample_rate == 48000


def assert_silent_video(path: Path, has_audio: bool):
    assert has_audio is False
    with av.open(path) as container:
        assert not container.streams.audio
        assert list(container.decode(video=0))


def test_video_without_portaudio(monkeypatch: pytest.MonkeyPatch, jpeg: bytes):
    monkeypatch.setitem(sys.modules, "sounddevice", None)  # import fails

    assert_silent_video(*record(SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera"), 0.3, with_audio=True))


def test_video_if_the_microphone_delivers_nothing(sounddevice: FakeSounddevice, monkeypatch: pytest.MonkeyPatch, jpeg: bytes):
    sounddevice.delivers = False
    recorder = SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera")
    monkeypatch.setattr(recorder, "MICROPHONE_TIMEOUT", 0.1)

    assert_silent_video(*record(recorder, 0.3, with_audio=True))
    assert all(stream.closed.wait(2) for stream in sounddevice.streams)


def test_video_if_the_system_has_no_microphone(sounddevice: FakeSounddevice, monkeypatch: pytest.MonkeyPatch, jpeg: bytes):
    monkeypatch.setattr(audio, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(audio, "_default_source_is_a_microphone", lambda: False)

    assert_silent_video(*record(SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera"), 0.3, with_audio=True))
    assert not sounddevice.streams


@pytest.mark.parametrize("media_class, expected", [("Audio/Source", True), ("Audio/Sink", False)])
def test_default_source_of_pipewire(monkeypatch: pytest.MonkeyPatch, media_class: str, expected: bool):
    output = f'id 57, type PipeWire:Interface:Node\n  * media.class = "{media_class}"\n'
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, output, ""))

    assert audio._default_source_is_a_microphone() is expected


def test_default_source_without_wireplumber(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(subprocess, "run", MagicMock(side_effect=FileNotFoundError("wpctl")))

    assert audio._default_source_is_a_microphone() is True


@pytest.mark.parametrize("release", ["released", "recording without audio"])
def test_prepared_microphone_is_closed_if_not_used(sounddevice: FakeSounddevice, jpeg: bytes, release: str):
    recorder = SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera")
    recorder.prepare_audio()
    recorder.prepare_audio()  # opened once only
    assert recorder._microphone and recorder._microphone.wait_ready(5)

    if release == "released":
        recorder.release_microphone()
    else:
        assert_silent_video(*record(recorder, 0.3))

    assert len(sounddevice.streams) == 1
    assert sounddevice.streams[0].closed.wait(2)


def test_resized_video_keeps_the_audio(sounddevice: FakeSounddevice, tmp_path: Path, jpeg: bytes):
    path, _ = record(SoftwareVideoRecorder(Camera(jpeg).next_frame, "MockCamera"), 0.6, with_audio=True)
    resized = tmp_path / "resized.mp4"

    resize_mp4(path, resized, 32)

    duration, onset = audio_of(resized)
    assert onset is not None
    assert duration == pytest.approx(audio_of(path)[0], abs=0.05)


def job_recording_audio(monkeypatch: pytest.MonkeyPatch, record_audio: bool, boomerang: bool, acquisition_service: MagicMock) -> JobModelVideo:
    monkeypatch.setattr(appconfig.actions.video[0].processing, "record_audio", record_audio)
    monkeypatch.setattr(appconfig.actions.video[0].processing, "boomerang", boomerang)

    return JobModelVideo(appconfig.actions.video[0], acquisition_service)


@pytest.mark.parametrize("record_audio, boomerang, expected", [(True, False, True), (True, True, False), (False, False, False)])
def test_job_records_audio(monkeypatch: pytest.MonkeyPatch, record_audio: bool, boomerang: bool, expected: bool):
    job = job_recording_audio(monkeypatch, record_audio, boomerang, MagicMock())

    assert job.records_audio is expected
    assert job.export().records_audio is expected


@pytest.mark.parametrize("has_audio, warnings", [(True, 0), (False, 1)])
def test_job_warns_if_audio_is_missing(monkeypatch: pytest.MonkeyPatch, has_audio: bool, warnings: int):
    sse = MagicMock()
    monkeypatch.setattr(video_module, "sse_service", sse)
    acquisition_service = MagicMock()
    acquisition_service.stop_recording.return_value = has_audio
    job = job_recording_audio(monkeypatch, True, False, acquisition_service)

    job.on_exit_capture()

    assert sse.dispatch_event.call_count == warnings


def test_interrupted_job_closes_active_recorder_once(monkeypatch):
    service = MagicMock()
    job = job_recording_audio(monkeypatch, True, False, service)
    job.on_enter_capture()
    job.close()
    job.close()
    service.stop_recording.assert_called_once()


def test_calibration_releases_microphone_on_countdown_failure():
    from photobooth.services.recorder.audio_delay_calibration import record_and_measure

    service = MagicMock()
    service.thrill_video.side_effect = RuntimeError("countdown failed")
    with pytest.raises(RuntimeError, match="countdown failed"):
        record_and_measure(service)
    service.release_microphone.assert_called_once()
