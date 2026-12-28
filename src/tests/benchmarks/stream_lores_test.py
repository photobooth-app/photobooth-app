import time

import av
import pytest
from av.video.reformatter import Interpolation, VideoReformatter
from simplejpeg import encode_jpeg_yuv_planes

from photobooth.services.backends.utils.webcam_pictures import PyavPreviewPicture, StreamFormat, decode_packet, encode_preview_frame
from tests import ASSETS_PATH

from .jpeg import QUALITY, check_jpeg, cv2_encode, cv2_scale, pillow_scale, simplejpeg_scale, turbojpeg_native_scale, turbojpeg_scale

SOURCE = str(ASSETS_PATH / "video4k.mjpg")


def pyav_scale_simplejpeg_encode(frame, scaler, width, height):
    yuv = scaler.reformat(
        frame, width=width, height=height, interpolation=Interpolation.BILINEAR, format="yuv420p", dst_color_range="JPEG"
    ).to_ndarray()
    u, v = yuv[height:].reshape(2, height // 2, width // 2)
    return encode_jpeg_yuv_planes(yuv[:height], u, v, quality=QUALITY)


def pyav_scale_cv2_encode(frame, scaler, width, height):
    bgr = scaler.reformat(frame, width=width, height=height, interpolation=Interpolation.BILINEAR, format="bgr24").to_ndarray()
    return cv2_encode(bgr)


def scale_stream(scale):
    count = 0
    last = None
    with av.open(SOURCE) as container:
        stream = container.streams.video[0]
        if scale in (pyav_scale_simplejpeg_encode, pyav_scale_cv2_encode):
            stream.codec_context.thread_type = "AUTO"
            scaler = VideoReformatter()
            for frame in container.decode(stream):
                last = scale(frame, scaler, frame.width // 2, frame.height // 2)
                count += 1
        else:
            for packet in container.demux(stream):
                if packet.size:
                    last = scale(bytes(packet))
                    count += 1
    return count, last


@pytest.mark.parametrize(
    "scale",
    [
        pytest.param(scale, marks=pytest.mark.benchmark(group=f"scale_stream_{method}"))
        for method, implementations in [
            ("pyav", (pyav_scale_simplejpeg_encode, pyav_scale_cv2_encode)),
            ("bilinear", (pillow_scale, cv2_scale)),
            ("scaled_decode", (simplejpeg_scale, turbojpeg_scale)),
            ("native_sampling", (turbojpeg_native_scale,)),
        ]
        for scale in implementations
    ],
)
def test_scale_stream(benchmark, scale):
    with av.open(SOURCE) as container:
        stream = container.streams.video[0]
        size = (stream.codec_context.width // 2, stream.codec_context.height // 2)
        expected = sum(1 for packet in container.demux(stream) if packet.size)
    count, last = benchmark(scale_stream, scale)
    assert count == expected > 0
    check_jpeg(last, size, reencoded=scale is not turbojpeg_native_scale)


@pytest.mark.parametrize("implementation", ["simplejpeg", "pyav"])
@pytest.mark.benchmark(group="mjpeg_preview_half_size")
def test_mjpeg_preview(benchmark, implementation):
    # The driver receives individual packets. Exclude file I/O and demuxing for both paths.
    with av.open(SOURCE) as container:
        stream = container.streams.video[0]
        codec = stream.codec_context
        fmt = StreamFormat("mjpeg", codec.width, codec.height, codec.pix_fmt, codec.color_range)
        pictures = [PyavPreviewPicture(bytes(packet), fmt, 2) for packet in container.demux(stream) if packet.size]

    scaler = VideoReformatter()

    def pyav_preview(picture):
        return encode_preview_frame(scaler, decode_packet(picture.data, fmt), fmt.color_range, picture.reduce_factor)

    encode = PyavPreviewPicture.to_jpeg if implementation == "simplejpeg" else pyav_preview

    def batch():
        return [encode(picture) for picture in pictures]

    results = benchmark(batch)
    assert len(results) == len(pictures) > 0
    for data in results:
        check_jpeg(data, (fmt.width // 2, fmt.height // 2))
    benchmark.extra_info.update(frames=len(results), output_bytes=sum(map(len, results)))


@pytest.mark.parametrize("factor", [1, 2, 4])
@pytest.mark.parametrize("preview", [False, True])
@pytest.mark.benchmark(group="mjpeg_recording", timer=time.process_time)
def test_mjpeg_recording(benchmark, factor, preview):
    """Measure both consumers on fresh pictures, without demux, disk or H.264."""
    with av.open(SOURCE) as container:
        stream = container.streams.video[0]
        codec = stream.codec_context
        fmt = StreamFormat("mjpeg", codec.width, codec.height, codec.pix_fmt, codec.color_range)
        packets = [bytes(packet) for packet in container.demux(stream) if packet.size][:10]

    def batch():
        jpeg = None
        for data in packets:
            picture = PyavPreviewPicture(data, fmt, factor)
            picture.video_requested = True
            frame = picture.to_video_frame()
            if preview:
                jpeg = picture.to_jpeg()
        return frame, jpeg

    frame, jpeg = benchmark(batch)
    expected = (fmt.width // factor, fmt.height // factor)
    assert (frame.width, frame.height) == expected
    if preview:
        check_jpeg(jpeg, expected, reencoded=factor != 1)
    benchmark.extra_info.update(frames=len(packets))
