import io
import logging
import sys
import time
from collections.abc import Generator
from contextlib import closing
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

import av
import av.codec.context
import av.error
from av.codec import Capabilities, Codec
from av.codec.codec import UnknownCodecError
from av.container import InputContainer
from av.video.reformatter import ColorRange, Interpolation, VideoReformatter
from simplejpeg import encode_jpeg_yuv_planes

from ...utils.helper import filename_str_time
from ...utils.resilientservice import PermanentFault
from ..config.groups.cameras import GroupCameraPyav
from .abstractbackend import AbstractBackend, StillRequest

logger = logging.getLogger(__name__)

input_ffmpeg_device = None
# determine the input device based on platform
if sys.platform == "win32":
    # https://ffmpeg.org/ffmpeg-devices.html#dshow  https://trac.ffmpeg.org/wiki/DirectShow
    input_ffmpeg_device = "dshow"
elif sys.platform == "darwin":
    # https://ffmpeg.org/ffmpeg-devices.html#avfoundation
    input_ffmpeg_device = "avfoundation"
elif sys.platform == "linux":
    # https://ffmpeg.org/ffmpeg-devices.html#video4linux2_002c-v4l2
    input_ffmpeg_device = "v4l2"


class WebcamPyavBackend(AbstractBackend):
    def __init__(self, config: GroupCameraPyav):
        self._config: GroupCameraPyav = config
        super().__init__(
            orientation=config.orientation,
            num_subdevices=1,
            idle_timeout=self._config.camera_standby_when_inactive_time if self._config.camera_standby_when_inactive else None,
        )

        # for debugging purposes output some information about underlying libs
        self._version_codec_info()

    def __str__(self):
        return f"{self.__class__.__name__}:{self._config.device_identifier}"

    def start(self):
        super().start()

        # not supported platform, will raise exception during startup. no exception during init to not break the overall app
        assert input_ffmpeg_device is not None, "the platform is not supported"

    def stop(self):
        super().stop()

    def _device_name_platform(self):
        return f"video={self._config.device_identifier}" if sys.platform == "win32" else f"{self._config.device_identifier}"

    def _handle_switchmode_init(self):
        pass

    def _handle_switchmode_video_mode(self):
        pass

    def _handle_switchmode_still_mode(self):
        pass

    def _handle_switchmode_standby(self):
        pass

    def setup_resource(self):
        pass

    def teardown_resource(self):
        pass

    def frame_generator(self, input_device: InputContainer, input_stream: av.VideoStream):
        consecutive_errors = 0

        demuxer = cast(Generator[av.Packet, None, None], input_device.demux(input_stream))

        try:
            while not self._stop_event.is_set():
                try:
                    packet = next(demuxer)
                    consecutive_errors = 0

                    yield packet

                except StopIteration as exc:  # EOFError in FFmpeg is raised by demux() as StopIteration (break while -> stop yield)
                    if sys.platform == "darwin":
                        # macOS seems it exhausts the iterator mid-stream.
                        # Do not break directly but retry several times.

                        consecutive_errors += 1

                        if consecutive_errors > 200:
                            # Genuine hardware loss: The device/demuxer is considered as finally dead
                            raise RuntimeError("Stream stalled. Too many consecutive StopIteration errors.") from exc

                        time.sleep(0.01)
                        # try to recreate iterator without reopening device
                        demuxer = cast(
                            Generator[av.Packet, None, None],
                            input_device.demux(input_stream),
                        )

                        continue
                    else:
                        # On Linux/Windows, if the demuxer exhausted,
                        # outer loop in run_service will try to reopen the camera if the service should still run
                        break

                except av.error.BlockingIOError as exc:
                    # Catching specific PyAV exception mapping to EAGAIN on Mac

                    consecutive_errors += 1

                    if consecutive_errors > 200:
                        raise RuntimeError(f"Stream stalled. Too many consecutive blocking errors: {exc}") from exc

                    time.sleep(0.01)

                    continue

                except av.error.ArgumentError as exc:
                    # could be raised during decoding when the camera disconnects - this is not a permanent error then.
                    raise RuntimeError(f"Error decoding camera frame! Error: {exc}") from exc
                except Exception as exc:
                    raise PermanentFault("Error decoding camera frame! Check the camera settings (device name, fps, resolution, ...)") from exc
        finally:
            demuxer.close()

    def decode_frame(self, packet: av.Packet):
        # for the rawvideo types and the mjpeg type, the camera packets consist of always 1 frame.
        # the packet is the jpeg data to be received using bytes(packet) or the raw yuv data.
        # in case we use mjpeg, we use the jpeg directly if possible. if we have rawvideo, we get the frame decoded
        # using packet.decode() and process the frame pixel data

        try:
            return packet.decode()[0]

        except av.error.ArgumentError as exc:
            # could be raised during decoding when the camera disconnects - this is not a permanent error then.
            raise RuntimeError(f"Error decoding camera frame! Error: {exc}") from exc
        except Exception as exc:
            del packet
            raise PermanentFault("Error decoding camera frame! Ensure the settings are correct (device name, fps, resolution, ...)") from exc

    @staticmethod
    def _target_preview_dimensions(width: int, height: int, reduce_factor: int) -> tuple[int, int]:
        # yuv420p requires even width and height
        target_w = max(2, (width // reduce_factor) & ~1)
        target_h = max(2, (height // reduce_factor) & ~1)
        return target_w, target_h

    def _encode_lores_frame(
        self,
        reformatter: VideoReformatter,
        frame: av.VideoFrame,
        src_color_range: int,
    ) -> bytes:
        target_w, target_h = self._target_preview_dimensions(frame.width, frame.height, self._config.preview_resolution_reduce_factor)

        if (target_w, target_h) != (frame.width, frame.height):
            reformatted = reformatter.reformat(
                frame,
                width=target_w,
                height=target_h,
                interpolation=Interpolation.BILINEAR,
                format="yuv420p",
                src_color_range=src_color_range,
                dst_color_range=ColorRange.JPEG,  # simplejpeg is full range
            )
        else:
            reformatted = reformatter.reformat(
                frame,
                format="yuv420p",
                src_color_range=src_color_range,
                dst_color_range=ColorRange.JPEG,  # simplejpeg is full range
            )

        out_w, out_h = reformatted.width, reformatted.height
        out_frame = reformatted.to_ndarray()

        # compress raw YUV420p to JPEG
        return encode_jpeg_yuv_planes(
            Y=out_frame[:out_h],
            U=out_frame.reshape(out_h * 3, out_w // 2)[out_h * 2 : out_h * 2 + out_h // 2],
            V=out_frame.reshape(out_h * 3, out_w // 2)[out_h * 2 + out_h // 2 :],
            quality=85,
            fastdct=True,
        )

    def run_service(self):
        reformatter = VideoReformatter()
        options = {
            "video_size": f"{self._config.cam_resolution_width}x{self._config.cam_resolution_height}",
        }

        if sys.platform == "darwin":
            if self._config.pixel_format != "auto":  # if auto, set nothing let's avfoundation choose
                options["pixel_format"] = self._config.pixel_format
            options["probesize"] = "10000000"
            options["analyzeduration"] = "2000000"
        else:
            if self._config.pixel_format == "auto":
                options["input_format"] = "mjpeg"
            else:
                options["input_format"] = self._config.pixel_format

        if self._config.cam_framerate > 0:
            # avfoundation has ntsc as default. webcams refuse to work with that framerate, so allow to set it explicit
            # dshow/v4l usually dont need this configured because their default seems reasonable.
            options["framerate"] = str(self._config.cam_framerate)

        while not self._stop_event.is_set():
            self._mode_machine.process_switchmode()

            if self._mode_machine.active_mode == "standby":
                time.sleep(0.1)
                continue

            try:
                logger.info(f"trying to open camera '{self._config.device_identifier}'")
                input_device = av.open(self._device_name_platform(), format=input_ffmpeg_device, options=options)
            except Exception as exc:
                logger.critical(f"cannot open camera, error {exc}. Likely the parameter set are not supported by the camera or camera name wrong.")
                raise exc

            with input_device:
                input_stream = input_device.streams.video[0]
                input_stream.codec_context.thread_type = av.codec.context.ThreadType.AUTO  # speed up processing
                input_stream.codec_context.thread_count = 0  # speed up processing
                codec_name = input_stream.codec_context.codec.name

                stream_w = input_stream.codec_context.width or self._config.cam_resolution_width
                stream_h = input_stream.codec_context.height or self._config.cam_resolution_height
                preview_w, preview_h = self._target_preview_dimensions(stream_w, stream_h, self._config.preview_resolution_reduce_factor)

                # 1 loop to spit out packet and frame information
                logger.info(f"input_device: {input_device}")
                logger.info(f"input_stream: {input_stream} (configured pixel_format: {self._config.pixel_format})")
                logger.info(f"color_range: {ColorRange(input_stream.codec_context.color_range).name} (Range JPEG=full, MPEG=limited)")
                logger.info(f"livestream resolution: {preview_w}x{preview_h}")

                frame_index = 0
                try:
                    with closing(self.frame_generator(input_device, input_stream)) as packets:
                        for packet in packets:
                            with self._hires_lock:
                                req = self._hires_queue.popleft() if self._hires_queue else None

                            # hires
                            if req:
                                if isinstance(req, StillRequest):
                                    if codec_name == "mjpeg":
                                        jpeg_bytes_hires = bytes(packet)
                                    elif codec_name == "rawvideo":
                                        frame = self.decode_frame(packet)
                                        image_bytesio = io.BytesIO()
                                        frame.to_image().save(image_bytesio, format="JPEG", quality=90)
                                        jpeg_bytes_hires = image_bytesio.getvalue()
                                        del frame
                                    else:
                                        raise PermanentFault(f"The webcam's codec {codec_name} is not supported!")

                                    # only capture one pic and return to lores streaming afterwards
                                    with NamedTemporaryFile(
                                        mode="wb",
                                        delete=False,
                                        dir="tmp",
                                        prefix=f"{filename_str_time()}_pyav_",
                                        suffix=".jpg",
                                    ) as f:
                                        f.write(jpeg_bytes_hires)

                                    with req.condition:
                                        req.result_file = Path(f.name)
                                        req.condition.notify_all()

                                    continue
                                else:
                                    logger.warning(f"this backend does not support {type(req)} requests")
                                    continue

                            # abort streaming on shutdown so process can join and close
                            if self._stop_event.is_set():
                                del packet  # del packet to allow buffer release in c ffmpeg python
                                break

                            self._mode_machine.process_switchmode()

                            if self._mode_machine.active_mode == "standby":
                                # no need to sleep here, because while loop is called on every frame only. otherwise pyav internal buffer runs full
                                # and floods logging
                                del packet  # del packet to allow buffer release in c ffmpeg python
                                break

                            skip_count = max(1, self._config.frame_skip_count)
                            frame_index += 1
                            if (frame_index - 1) % skip_count != 0:
                                continue

                            frame = self.decode_frame(packet)
                            jpeg_bytes = self._encode_lores_frame(reformatter, frame, input_stream.codec_context.color_range)
                            del frame

                            with self._lores_data[0].condition:
                                self._lores_data[0].data = jpeg_bytes
                                self._lores_data[0].condition.notify_all()

                            self._frame_tick()
                finally:
                    packet = None
                    input_stream.codec_context.flush_buffers()

        logger.info("pyav_img_acquisition finished, exit")

    def _version_codec_info(self):
        logger.info(f"PyAv location {av.__file__}, package version {av.__version__}")
        logger.info(f"PyAv uses ffmpeg version {av.ffmpeg_version_info}")
        logger.info(f"PyAv library versions: {av.library_versions}")

        for codec in av.codecs_available:
            try:
                o_codec = Codec(codec, "w")  # choose codec for writing otherwise it's decoders
            except UnknownCodecError:
                pass
            else:
                if "264" in o_codec.name:
                    capabs = []
                    for cap in Capabilities:
                        if o_codec.capabilities & cap.value:
                            capabs.append(cap.name)

                    logger.debug(f"- {o_codec.name} | {o_codec.long_name} | Hardware: {'hardware' in capabs} | Capabilities: {capabs}")
