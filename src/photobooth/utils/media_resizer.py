import logging
import shutil
from pathlib import Path
from typing import Literal

import av
import av.codec.context
import piexif
from av import VideoStream
from PIL import Image, ImageSequence
from simplejpeg import decode_jpeg, decode_jpeg_header, encode_jpeg

logger = logging.getLogger(__name__)
FullResamplingMethod = Literal["bilinear", "bicubic", "lanczos"]
ImageResamplingMethod = Literal["fast", FullResamplingMethod]


def get_pil_resampling(method: ImageResamplingMethod) -> Image.Resampling:
    if method == "fast":
        return Image.Resampling.BILINEAR
    return Image.Resampling[method.upper()]


def draft_to_scale(image: Image.Image, factor: float):
    """
    Let libjpeg decode at 1/2, 1/4 or 1/8 of the size, as far as that still covers the image scaled by factor.
    Much faster than decoding all pixels and scaling them down. No effect on other formats or on loaded images.
    """
    image.draft(None, (max(1, round(image.width * factor)), max(1, round(image.height * factor))))


def resize_jpeg_pillow(
    filepath_in: Path, filepath_out: Path, scaled_min_length: int, method: Image.Resampling = Image.Resampling.BICUBIC, quality: int = 85
):
    with Image.open(filepath_in) as image:
        if max(image.size) <= scaled_min_length:
            shutil.copyfile(filepath_in, filepath_out)
            return

        # thumbnail() alone drafts for twice the square box, which a 16:9 photo does not cover, so it decodes all pixels
        draft_to_scale(image, scaled_min_length / max(image.size))
        image.thumbnail((scaled_min_length, scaled_min_length), resample=method)
        # Keep the orientation tag for the processing pipeline, like the fast path.
        image.save(filepath_out, quality=quality, exif=image.info.get("exif", b""))


def resize_jpeg_simplejpeg(filepath_in: Path, filepath_out: Path, scaled_min_length: int, quality: int = 85):

    with open(filepath_in, "rb") as file_in:
        jpeg_bytes_in = file_in.read()

    height, width, _, _ = decode_jpeg_header(jpeg_bytes_in)
    original_length = max(width, height)  # scale for the max length
    scaling_factor = scaled_min_length / original_length

    # simplejpeg will pick the closest fast scaling factor (1/2, 1/4, 1/8)
    target_height = int(height * scaling_factor)
    target_width = int(width * scaling_factor)

    if scaling_factor > 1:
        buffer_out = jpeg_bytes_in
    else:
        decoded_img = decode_jpeg(jpeg_bytes_in, min_height=target_height, min_width=target_width, fastdct=True)
        buffer_out = encode_jpeg(decoded_img, quality=quality, fastdct=True)

    with open(filepath_out, "wb") as file_out:
        file_out.write(buffer_out)

    # transplanting the exif data to newly produced output because we use the orientation tag to rotate without encoding.
    # same as pillow exif_transpose
    piexif.insert(piexif.dump(piexif.load(str(filepath_in))), str(filepath_out))


def resize_jpeg(filepath_in: Path, filepath_out: Path, scaled_min_length: int, resampling: ImageResamplingMethod = "fast", quality: int = 85):
    if resampling == "fast":
        resize_jpeg_simplejpeg(filepath_in, filepath_out, scaled_min_length, quality=quality)
    else:
        resize_jpeg_pillow(filepath_in, filepath_out, scaled_min_length, get_pil_resampling(resampling), quality=quality)


def resize_webp_avif_gif_pillow(
    filepath_in: Path, filepath_out: Path, scaled_min_length: int, resampling: ImageResamplingMethod = "bicubic", quality: int = 85
):
    """Scale an animated image sequence (GIF/WebP/AVIF) and preserve frame durations."""

    # format specific optimizations:
    FORMAT_OPTIONS = {
        ".gif": {"optimize": True},
        ".webp": {"quality": quality, "method": 0, "lossless": False},
        ".avif": {"quality": quality, "speed": 10, "lossless": False},
    }
    try:
        format_params = FORMAT_OPTIONS[filepath_out.suffix.lower()]
    except KeyError as exc:
        raise RuntimeError(f"Unsupported format: {filepath_out.suffix.lower()}") from exc

    method = get_pil_resampling(resampling)
    pil_animated_img = Image.open(filepath_in)
    durations: list[int] = []
    resized_frames: list[Image.Image] = []
    for frame in ImageSequence.Iterator(pil_animated_img):
        frame.load()  # ensure metadata is parsed so for AVIF/WEBP duration is avail. GIF is different and would not need this.
        thumb = frame.copy()
        thumb.thumbnail((scaled_min_length, scaled_min_length), method)
        resized_frames.append(thumb)
        d = frame.info.get("duration", pil_animated_img.info.get("duration", 1000))
        durations.append(int(d))

    # Save output
    resized_frames[0].save(
        filepath_out,
        format=None,
        save_all=True,
        append_images=resized_frames[1:],
        duration=durations,
        loop=0,
        **format_params,
    )


def resize_gif_pyav(filepath_in: Path, filepath_out: Path, scaled_min_length: int):
    with av.open(filepath_in) as container_in, av.open(filepath_out, mode="w") as container_out:
        stream_in = container_in.streams.video[0]
        tb_in = stream_in.time_base  # GIF timebase (usually 1/100)
        assert tb_in

        # --- Determine output size from first frame
        first_frame = next(container_in.decode(stream_in))
        w, h = first_frame.width, first_frame.height

        scale = scaled_min_length / max(w, h)
        if scale < 1.0:
            new_w = int(w * scale)
            new_h = int(h * scale)
        else:
            new_w, new_h = w, h

        # Rewind
        container_in.seek(0)

        # --- OUTPUT ---
        stream_out = container_out.add_stream("gif", rate=25)
        stream_out.time_base = tb_in
        stream_out.codec_context.time_base = tb_in
        stream_out.codec_context.width = new_w
        stream_out.codec_context.height = new_h
        stream_out.codec_context.pix_fmt = "rgb8"

        last_pts = 0
        rescaled = None

        # --- STREAMING DECODE → RESCALE → ENCODE ---
        for frame in container_in.decode(stream_in):
            assert frame.pts is not None
            last_pts = frame.pts + frame.duration

            # Rescale + convert to rgb8 using libswscale
            rescaled = frame.reformat(width=new_w, height=new_h, format="rgb8", interpolation="BICUBIC")

            for packet in stream_out.encode(rescaled):
                container_out.mux(packet)

        # --- Duplicate last frame ---
        if rescaled is not None:
            # dup = rescaled
            rescaled.pts = last_pts
            for packet in stream_out.encode(rescaled):
                container_out.mux(packet)

        # --- Flush ---
        for packet in stream_out.encode():
            container_out.mux(packet)


def resize_mp4(filepath_in: Path, filepath_out: Path, scaled_min_length: int):
    def scale_image_to_min_longest_side(width: int, height: int, max_longest_side: int):
        longest_side = max(width, height)

        # Only scale down if it's larger than the max allowed
        if longest_side <= max_longest_side:
            return width, height  # no scaling needed

        scale_factor = max_longest_side / longest_side
        new_width = int(width * scale_factor)
        new_height = int(height * scale_factor)

        new_width += new_width % 2  # round up to nearest even number
        new_height += new_height % 2  # round up to nearest even number

        return new_width, new_height

    with av.open(filepath_in) as input, av.open(filepath_out, mode="w", options={"movflags": "faststart"}) as output:
        in_stream = input.streams.video[0]
        in_audio = input.streams.audio[0] if input.streams.audio else None

        in_stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO  # speed up decoding, see benchmark results.
        in_stream.codec_context.thread_count = 0
        in_fps = in_stream.codec_context.framerate  # or input_stream.average_rate?
        in_time_base = in_stream.time_base
        assert in_time_base, "cannot determine timebase of input stream"

        ow, oh = scale_image_to_min_longest_side(in_stream.codec_context.width, in_stream.codec_context.height, scaled_min_length)
        out_stream: VideoStream = output.add_stream("h264", rate=in_fps)  # rate is fps
        out_stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO  # speed up encoding
        out_stream.codec_context.thread_count = 0
        out_stream.codec_context.width = ow
        out_stream.codec_context.height = oh
        out_stream.time_base = in_time_base
        out_stream.codec_context.time_base = in_time_base  # Critical to sync timebase for stream/codec!
        out_stream.codec_context.options["preset"] = "veryfast"
        out_stream.codec_context.options["crf"] = "23"  # 23 default, 17-18 is visually lossless
        # output_stream.codec_context.bit_rate = 5000000  # 5000k==5Mbps seems reasonable for simple streams in the 1080range

        # audio is copied as it is
        out_audio = output.add_stream_from_template(in_audio) if in_audio else None

        for packet in input.demux([stream for stream in (in_stream, in_audio) if stream]):
            if out_audio and packet.stream is in_audio:
                if packet.dts is not None:  # demux ends with an empty packet
                    packet.stream = out_audio
                    output.mux(packet)
                continue

            for frame in in_stream.decode(packet):
                # Das Frame in der Zielgröße skalieren
                scaled_frame = frame.reformat(
                    width=out_stream.codec_context.width,
                    height=out_stream.codec_context.height,
                    # interpolation=Interpolation.BILINEAR, # default is BILINEAR
                )

                # Das skalierte Frame in den Ausgabestream codieren
                for packet in out_stream.encode(scaled_frame):
                    output.mux(packet)

        # Restliche Frames flushen
        for packet in out_stream.encode():
            output.mux(packet)


def resize(filepath_in: Path, filepath_out: Path, scaled_min_length: int, resampling: ImageResamplingMethod = "fast", quality: int = 85) -> None:
    assert isinstance(filepath_in, Path)
    assert isinstance(filepath_out, Path)

    suffix = filepath_in.suffix

    # logger.debug(f"resize {filepath_in} to length {scaled_min_length}, save in {filepath_out}")

    if suffix.lower() in (".jpg", ".jpeg"):
        resize_jpeg(filepath_in, filepath_out, scaled_min_length, resampling, quality=quality)
    elif suffix.lower() == ".gif":
        resize_gif_pyav(filepath_in, filepath_out, scaled_min_length)
        # could be done by pillow also, but pillow is very slow at it, so we use pyav.
    elif suffix.lower() == ".mp4":
        resize_mp4(filepath_in, filepath_out, scaled_min_length)
    elif suffix.lower() in (".webp", ".avif"):
        resize_webp_avif_gif_pillow(filepath_in, filepath_out, scaled_min_length, resampling, quality=quality)
    else:
        raise RuntimeError(f"filetype with suffix '{suffix}' not supported")
