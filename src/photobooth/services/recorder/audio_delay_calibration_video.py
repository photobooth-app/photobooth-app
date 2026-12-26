"""The video a phone plays to calibrate the audio delay, and what it is made of.

The video is part of the documentation only, the app does not ship it. Render it again after a change:
uv run python -m photobooth.services.recorder.audio_delay_calibration_video \\
    ../photobooth-docs/docs/assets/mediaprocessing/audio-delay-calibration.mp4
The sound, audio_delay_calibration.wav, is the syllable "ta" spoken by ffmpeg's flite (voice slt), trimmed.
"""

import argparse
import wave
from pathlib import Path

import av
import numpy as np

# what the video is made of, the analysis in audio_delay_calibration.py looks for the same
VIDEO_FPS = 60
FLASH_PICTURES = 9  # 150 ms
# pictures between two words; 0.5 to 0.8 s, all different, so no shifted rhythm fits. Repeats after 9.1 s
GAP_PICTURES = [31, 43, 35, 47, 33, 39, 45, 32, 41, 37, 46, 34, 44, 38]
WORD_FILE = Path(__file__).with_name("audio_delay_calibration.wav")  # "ta": noise suppression removes beeps

SIZE = (90, 160)  # plain black and white, the phone scales it up
RATE = 48000
REPETITIONS = 6  # of the pattern, 54 s. The video loops, so it ends exactly where the pattern starts again
FIRST = 12  # pictures before the first word


def render(target: Path):
    with wave.open(str(WORD_FILE)) as file:
        assert (file.getframerate(), file.getnchannels(), file.getsampwidth()) == (RATE, 1, 2)
        word = np.frombuffer(file.readframes(file.getnframes()), np.int16)

    pictures_total = REPETITIONS * sum(GAP_PICTURES)
    events = [FIRST]
    for gap in (GAP_PICTURES * REPETITIONS)[:-1]:
        events.append(events[-1] + gap)

    audio = np.zeros(pictures_total * RATE // VIDEO_FPS, np.int16)
    flashing = np.zeros(pictures_total, bool)
    for event in events:
        start = event * RATE // VIDEO_FPS
        audio[start : start + len(word)] = word
        flashing[event : event + FLASH_PICTURES] = True

    black, white = (av.VideoFrame.from_ndarray(np.full(SIZE, level, np.uint8), format="gray").reformat(format="yuv420p") for level in (0, 255))
    target.parent.mkdir(parents=True, exist_ok=True)
    with av.open(str(target), "w", options={"movflags": "faststart"}) as out:
        video = out.add_stream("libx264", rate=VIDEO_FPS, options={"crf": "20", "preset": "veryslow"})
        video.codec_context.width, video.codec_context.height, video.codec_context.pix_fmt = SIZE[1], SIZE[0], "yuv420p"
        sound = out.add_stream("aac", rate=RATE, layout="mono")
        sound.codec_context.bit_rate = 64_000

        for index, on in enumerate(flashing):
            picture = white if on else black
            picture.pts = index
            out.mux(video.encode(picture))
        out.mux(video.encode())

        for index in range(0, len(audio), 1024):
            chunk = av.AudioFrame.from_ndarray(audio[index : index + 1024].reshape(1, -1), format="s16", layout="mono")
            chunk.sample_rate, chunk.pts = RATE, index
            out.mux(sound.encode(chunk))
        out.mux(sound.encode())

    print(f"{target}: {len(events)} words in {pictures_total / VIDEO_FPS:.1f} s, {target.stat().st_size // 1024} KiB")


def main():
    parser = argparse.ArgumentParser(description="Render the test video for the audio delay calibration.")
    parser.add_argument("target", type=Path, help="the mp4 file to write")
    render(parser.parse_args().target)


if __name__ == "__main__":
    main()
