import wave
from fractions import Fraction
from pathlib import Path

import av
import numpy as np
import pytest

from photobooth.services.recorder import audio_delay_calibration, audio_delay_calibration_video

RATE = 48000


def word_times(until: float) -> np.ndarray:
    """when the calibration video says the word, the screen flashes at the same time"""
    gaps = np.array(audio_delay_calibration.GAP_PICTURES * 3) / audio_delay_calibration.VIDEO_FPS
    times = 0.2 + np.concatenate(([0], np.cumsum(gaps)))
    return times[times < until]


def recording(path: Path, delay: float = 0.0, start: float = 3.0, screen: bool = True, sound: bool = True, distractions: bool = False) -> Path:
    """what the booth records with a phone in front of the camera, the sound delay seconds later than the picture"""
    seconds, fps, flash = 8, 25, audio_delay_calibration.FLASH_PICTURES / audio_delay_calibration.VIDEO_FPS
    times = word_times(start + seconds + 1)
    rng = np.random.default_rng(1)
    desk = rng.normal(130, 25, (45, 80)).clip(0, 255).repeat(8, axis=0).repeat(8, axis=1)

    with wave.open(str(audio_delay_calibration.WORD_FILE)) as file:
        word = np.frombuffer(file.readframes(file.getnframes()), np.int16) / 32767
    samples = np.zeros((start + seconds + 2).__ceil__() * RATE)
    for time in times + delay:
        position = round(time * RATE)
        if sound and 0 <= position < len(samples) - len(word):
            samples[position : position + len(word)] = word
    samples = samples[round(start * RATE) :][: seconds * RATE].astype(np.float32)

    with av.open(str(path), "w") as out:
        video = out.add_stream("libx264", rate=fps, options={"preset": "ultrafast"})
        video.codec_context.width, video.codec_context.height, video.codec_context.pix_fmt = 640, 360, "yuv420p"
        audio = out.add_stream("aac", rate=RATE, layout="mono")

        for index in range(seconds * fps):
            now = start + index / fps
            picture = desk + 4 * np.sin(index / 17)  # exposure drifts
            flashing = screen and bool((((now - times) >= 0) & ((now - times) < flash)).any())
            picture[180:280, 250:420] = 235 if flashing else 30
            if distractions:
                picture[20:100, 40:300] = 200 if (index // 7) % 3 else 90  # something flickering on its own
                hand = 100 + int(300 * (0.5 + 0.5 * np.sin(index / 23)))
                picture[220:360, hand : hand + 80] = 120
            frame = av.VideoFrame.from_ndarray(picture.clip(0, 255).astype(np.uint8), format="gray").reformat(format="yuv420p")
            frame.pts, frame.time_base = index, Fraction(1, fps)
            out.mux(video.encode(frame))
        out.mux(video.encode())

        for index in range(0, len(samples), 1024):
            chunk = av.AudioFrame.from_ndarray(samples[index : index + 1024].reshape(1, -1), format="flt", layout="mono")
            chunk.sample_rate, chunk.pts = RATE, index
            out.mux(audio.encode(chunk))
        out.mux(audio.encode())

    return path


@pytest.mark.parametrize("delay", [-0.2, 0.0, 0.145, 0.45])
def test_measures_the_delay(tmp_path: Path, delay: float):
    result = audio_delay_calibration.measure(recording(tmp_path / "video.mp4", delay=delay))

    assert result.reason is None and result.offset_ms is not None
    # a picture shows an event up to one picture after it happened
    assert result.offset_ms == pytest.approx(delay * 1000 - 20, abs=20)
    assert result.audio_delay == 5 * round(-result.offset_ms / 5)


@pytest.mark.parametrize("start", [1.3, 9.9, 17.4])
def test_any_part_of_the_video_will_do(tmp_path: Path, start: float):
    result = audio_delay_calibration.measure(recording(tmp_path / "video.mp4", delay=0.09, start=start))

    assert result.offset_ms == pytest.approx(70, abs=20)


def test_finds_the_screen_between_other_movements(tmp_path: Path):
    result = audio_delay_calibration.measure(recording(tmp_path / "video.mp4", delay=0.145, distractions=True))

    assert result.offset_ms == pytest.approx(125, abs=20)


@pytest.mark.parametrize(
    "kwargs, reason",
    [
        ({"sound": False}, "no_sound"),
        ({"screen": False}, "no_screen"),
        ({"screen": False, "distractions": True}, "no_screen"),
    ],
)
def test_gives_a_reason_instead_of_a_doubtful_value(tmp_path: Path, kwargs: dict, reason: str):
    result = audio_delay_calibration.measure(recording(tmp_path / "video.mp4", **kwargs))

    assert result.reason == reason
    assert result.audio_delay is None


def test_rendered_video_has_the_rhythm_the_analysis_expects(tmp_path: Path):
    audio_delay_calibration_video.render(tmp_path / "calibration.mp4")

    with av.open(str(tmp_path / "calibration.mp4")) as container:
        times, bright = zip(*((f.time, f.to_ndarray(format="gray")[::32, ::32].mean() > 128) for f in container.decode(video=0)), strict=True)
    flashes = np.array([t for t, before, now in zip(times[1:], bright, bright[1:], strict=False) if now and not before])

    gaps = np.round(np.diff(flashes) * audio_delay_calibration.VIDEO_FPS).astype(int).tolist()
    assert gaps == (audio_delay_calibration.GAP_PICTURES * 6)[: len(gaps)]
    # it loops, so the rhythm goes on across the end
    assert len(times) == 6 * sum(audio_delay_calibration.GAP_PICTURES)
