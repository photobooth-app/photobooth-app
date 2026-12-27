"""Find the value of the audio delay with a phone held in front of the camera.

The phone plays the test video of the documentation (made by audio_delay_calibration_video.py): the screen flashes
white while a voice says "ta", in an irregular rhythm. A short video is recorded and the time between each flash seen
and word heard is measured. The screen is found by its flashing in the rhythm of the words, so hands, monitors and the
orientation of the phone do not matter. Anything doubtful gives no value but a reason.
"""

import logging
import time
import wave
from pathlib import Path
from typing import Literal

import av
import cv2
import numpy as np
from pydantic import BaseModel

from ..acquisition import AcquisitionService
from .audio_delay_calibration_video import FLASH_PICTURES, GAP_PICTURES, VIDEO_FPS, WORD_FILE

logger = logging.getLogger(__name__)

RECORD_SECONDS = 8
RECORD_FRAMERATE = 30
DELAY_MIN, DELAY_MAX = -500, 1000  # range of the setting, ms

_RATE = 48000
_FLASH = FLASH_PICTURES / VIDEO_FPS
_PERIOD = sum(GAP_PICTURES) / VIDEO_FPS
_CYCLE = np.concatenate(([0], np.cumsum(GAP_PICTURES)[:-1])) / VIDEO_FPS  # word times within one repetition
_SIZE = (320, 180)  # pictures are analysed scaled down


Reason = Literal["no_microphone", "no_sound", "other_sound", "no_screen", "too_few_flashes", "inconsistent", "out_of_range"]


class AudioDelayMeasurement(BaseModel):
    reason: Reason | None = None  # why there is no value
    offset_ms: int | None = None  # how much later the sound is than the picture, negative if it is earlier
    audio_delay: int | None = None  # the setting that makes them match


def record_and_measure(acquisition_service: AcquisitionService) -> AudioDelayMeasurement:
    """Record a video the way the video action does, but without delaying the audio, and analyse it. Blocks."""
    try:
        acquisition_service.thrill_video(with_audio=True)
        time.sleep(1.0)  # camera and microphone wake up, as they do during a countdown
        file = acquisition_service.start_recording(video_framerate=RECORD_FRAMERATE, with_audio=True, audio_delay=0)
    except Exception:
        acquisition_service.release_microphone()
        raise

    try:
        try:
            time.sleep(RECORD_SECONDS)
        finally:
            has_audio = acquisition_service.stop_recording()

        measurement = measure(file) if has_audio else AudioDelayMeasurement(reason="no_microphone")
    finally:
        file.unlink(missing_ok=True)

    logger.info(f"audio delay calibration: {measurement}")
    return measurement


def measure(video: Path) -> AudioDelayMeasurement:
    """analyse a recording of the calibration video"""
    times, pictures = _read_pictures(video)
    audio, audio_start = _read_audio(video)

    words = _heard(audio) + audio_start
    if len(words) < 6:
        return AudioDelayMeasurement(reason="no_sound")

    shift, fits = _fit_rhythm(words)
    if fits.sum() < 6 or fits.mean() < 0.6:
        return AudioDelayMeasurement(reason="other_sound")
    words = words[fits]

    # all times a word is due, also those not heard at the edges of the recording
    cycles = np.arange(np.floor((times[0] - 2 - shift) / _PERIOD), np.ceil((times[-1] + 2 - shift) / _PERIOD) + 1)
    due = (shift + cycles[:, None] * _PERIOD + _CYCLE[None, :]).ravel()
    due = due[(due > times[0] - 2) & (due < times[-1] + 2)]

    screen, rough_offset = _find_screen(times, pictures, due)
    if screen is None:
        return AudioDelayMeasurement(reason="no_screen")

    offsets = _offsets(times, pictures[:, screen].mean(axis=1), words, rough_offset)
    if len(offsets) < 8:
        return AudioDelayMeasurement(reason="too_few_flashes")

    good = np.abs(offsets - np.median(offsets)) <= 0.06
    logger.debug(f"audio delay calibration, single offsets in ms: {np.round(offsets * 1000).astype(int).tolist()}")
    if good.sum() < 8 or good.mean() < 0.75 or offsets[good].std() > 0.035:
        return AudioDelayMeasurement(reason="inconsistent")

    offset_ms = round(float(offsets[good].mean()) * 1000)
    audio_delay = 5 * round(-offset_ms / 5)
    if not DELAY_MIN <= audio_delay <= DELAY_MAX:
        return AudioDelayMeasurement(reason="out_of_range", offset_ms=offset_ms)

    return AudioDelayMeasurement(offset_ms=offset_ms, audio_delay=audio_delay)


def _read_pictures(video: Path) -> tuple[np.ndarray, np.ndarray]:
    times, pictures = [], []
    with av.open(video) as container:
        for frame in container.decode(video=0):
            times.append(frame.time)
            pictures.append(frame.reformat(width=_SIZE[0], height=_SIZE[1], format="gray").to_ndarray())

    return np.array(times), np.stack(pictures).astype(np.float32)


def _read_audio(video: Path) -> tuple[np.ndarray, float]:
    """mono samples at _RATE and the time of the first one"""
    resampler = av.AudioResampler(format="flt", layout="mono", rate=_RATE)
    start, chunks = None, []
    with av.open(video) as container:
        if container.streams.audio:
            for frame in container.decode(audio=0):
                start = frame.time if start is None else start
                chunks.extend(resampled.to_ndarray()[0] for resampled in resampler.resample(frame))

    return (np.concatenate(chunks) if chunks else np.zeros(0, np.float32)), start or 0.0


def _heard(audio: np.ndarray) -> np.ndarray:
    """times at which the word is heard (matched filter, envelope of the cross correlation)"""
    if not audio.any():
        return np.zeros(0)

    with wave.open(str(WORD_FILE)) as file:
        word = np.frombuffer(file.readframes(file.getnframes()), np.int16) / 32767

    length = 1 << int(np.ceil(np.log2(len(audio) + len(word))))
    spectrum = np.fft.fft(audio, length) * np.conj(np.fft.fft(word, length))
    spectrum[length // 2 + 1 :] = 0
    spectrum[1 : length // 2] *= 2
    match = np.abs(np.fft.ifft(spectrum))[: len(audio)]

    threshold = max(0.25 * np.percentile(match, 99.5), 1e-3)
    apart = int(0.35 * _RATE)  # words are at least half a second apart
    peaks = []
    while match.max() > threshold:
        peak = int(np.argmax(match))
        peaks.append(peak)
        match[max(0, peak - apart) : peak + apart] = 0

    return np.sort(peaks) / _RATE


def _fit_rhythm(words: np.ndarray, tolerance: float = 0.03) -> tuple[float, np.ndarray]:
    """the shift of the pattern that explains most heard words, and which words it explains"""
    best_shift, best = 0.0, np.zeros(len(words), bool)
    for shift in (words[:, None] - _CYCLE[None, :]).ravel():
        distance = (words[:, None] - shift - _CYCLE[None, :] + _PERIOD / 2) % _PERIOD - _PERIOD / 2
        fits = np.abs(distance).min(axis=1) < tolerance
        if fits.sum() > best.sum():
            best_shift, best = float(shift), fits

    return best_shift, best


def _without_slow_changes(values: np.ndarray, width: int) -> np.ndarray:
    """remove the running mean along the first axis: exposure drifting, a hand moving"""
    before = width // 2
    padded = np.pad(values, [(before, width - before)] + [(0, 0)] * (values.ndim - 1), mode="edge")
    total = np.cumsum(padded, axis=0, dtype=np.float32)

    return values - (total[width:] - total[:-width]) / width


def _find_screen(times: np.ndarray, pictures: np.ndarray, due: np.ndarray) -> tuple[np.ndarray | None, float]:
    """the area that flashes in the rhythm, and roughly how much later the sound is"""
    width = max(3, round(0.65 / float(np.median(np.diff(times)))))
    pixels = _without_slow_changes(pictures.reshape(len(times), -1), width)
    pixels -= pixels.mean(axis=0)
    # a pixel which hardly changes cannot win
    pixels /= np.maximum(np.linalg.norm(pixels, axis=0), 4 * np.sqrt(len(times)))

    offsets = np.arange(-1.1, 0.7, 0.01)  # the range of the setting and a bit more
    flashing = np.empty((len(offsets), len(times)), np.float32)
    for index, offset in enumerate(offsets):
        since = times[:, None] - (due[None, :] - offset)
        flashing[index] = ((since >= 0) & (since < _FLASH)).any(axis=1)
    flashing = _without_slow_changes(flashing.T, width).T
    flashing -= flashing.mean(axis=1, keepdims=True)
    flashing /= np.linalg.norm(flashing, axis=1, keepdims=True) + 1e-9

    correlation = flashing @ pixels  # offsets x pixels
    score = np.sort(correlation, axis=1)[:, -150:].mean(axis=1)
    best = int(np.argmax(score))
    if score[best] < 0.5:
        return None, 0.0

    matching = (correlation[best] > max(0.4, 0.7 * score[best])).reshape(pictures.shape[1:])
    _, labels, stats, _ = cv2.connectedComponentsWithStats(matching.astype(np.uint8), connectivity=4)
    areas = stats[1:, cv2.CC_STAT_AREA]  # label 0 is what does not match
    if not len(areas) or areas.max() < 100:
        return None, 0.0

    return labels == 1 + int(areas.argmax()), float(offsets[best])


def _offsets(times: np.ndarray, brightness: np.ndarray, words: np.ndarray, rough_offset: float) -> np.ndarray:
    """for every heard word the time since the first picture of its flash, if there is a clear one"""
    swing = np.percentile(brightness, 95) - np.percentile(brightness, 30)
    offsets = []
    for word in words:
        due = word - rough_offset
        if due - 0.2 < times[0] or due + 0.2 > times[-1]:
            continue

        before = brightness[(times >= due - 0.25) & (times < due - 0.08)]
        around = np.flatnonzero((times >= due - 0.12) & (times < due + 0.2))
        if not len(before) or not len(around):
            continue

        low, high = np.median(before), brightness[around].max()
        if high - low < 0.5 * swing:
            continue

        half = (low + high) / 2
        rising = around[(around > 0) & (brightness[around] > half) & (brightness[around - 1] <= half)]
        if len(rising):
            seen = times[rising]
            offsets.append(word - seen[np.argmin(np.abs(seen - due))])

    return np.array(offsets)
