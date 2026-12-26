"""
AppConfig class providing central config

"""

import sys
from collections.abc import Iterator
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt

from .. import messages
from ..baseconfig import SaveIssue, new_item_default
from ..config_id import ConfigId
from ..enabled_if import enabled_if

Orientation = Literal["1: 0°", "2: 0° mirrored", "3: 180°", "4: 180° mirrored", "5: 90° mirrored", "6: 90°", "7: 270° mirrored", "8: 270°"]


class BaseModelCamera(BaseModel):
    model_config = ConfigDict(json_schema_extra=enabled_if(camera_standby_when_inactive=("camera_standby_when_inactive_time",)))

    orientation: Orientation = Field(
        default="1: 0°",
        description="Choose the orientation of the camera. 0° is the default and changes nothing. The orientation is set in the EXIF data, so transformations are applied losslessly.",
    )

    camera_standby_when_inactive: bool = Field(
        title="Standby When Inactive",
        default=True,
        description="When enabled, the app tries to disable the camera's live preview when none is requested. It helps to avoid sensor overheating on older cameras by setting viewfinder=0.",
    )
    camera_standby_when_inactive_time: int = Field(
        title="Standby Delay (s)",
        default=30,
        ge=10,
        le=300,
        description="Seconds without a live preview request after which the camera goes into standby.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )


class GroupCameraVirtual(BaseModelCamera):
    model_config = ConfigDict(title="Virtual Camera")
    backend_type: Literal["VirtualCamera"] = "VirtualCamera"

    framerate: int = Field(
        title="Frame Rate",
        default=15,
        ge=5,
        le=30,
        description="Reduce the frame rate to save CPU/GPU on the device displaying the live preview.",
        json_schema_extra={"ui_schema_extra": {"slider": True}, "computeIntense": True},
    )
    emulate_hires_static_still: bool = Field(
        default=False,
        description="Deliver a high-resolution still image instead of the demo video. Useful to test processing times by emulating high-resolution cameras.",
    )
    emulate_multicam_capture_devices: int = Field(
        default=4,
        ge=2,
        le=20,
        description="Number of emulated cameras for synchronized wigglegram captures.",
    )


class GroupCameraPicamera2(BaseModelCamera):
    model_config = ConfigDict(title="Picamera2")
    backend_type: Literal["Picamera2"] = "Picamera2"

    camera_num: NonNegativeInt = Field(
        title="Camera Number",
        default=0,
        description="Camera number. Usually 0 or 1.",
        json_schema_extra={"list_api": "/api/admin/enumerate/cameras/Picamera2"},
    )
    CAPTURE_CAM_RESOLUTION_WIDTH: PositiveInt = Field(
        title="Photo Resolution Width",
        default=4608,
        description="Width of the high-resolution photo.",
    )
    CAPTURE_CAM_RESOLUTION_HEIGHT: PositiveInt = Field(
        title="Photo Resolution Height",
        default=2592,
        description="Height of the high-resolution photo.",
    )
    PREVIEW_CAM_RESOLUTION_WIDTH: int = Field(
        title="Video Resolution Width",
        default=2304,
        ge=500,
        le=3500,  # hardware encoder in pi only supports max 4000 width/height
        description="Camera resolution (width) for live video.",
    )
    PREVIEW_CAM_RESOLUTION_HEIGHT: int = Field(
        title="Video Resolution Height",
        default=1296,
        ge=500,
        le=2500,  # hardware encoder in pi only supports max 4000 width/height
        description="Camera resolution (height) for live video.",
    )
    LIVEVIEW_RESOLUTION_WIDTH: int = Field(
        title="Live Preview Resolution Width",
        default=1152,
        ge=500,
        le=3500,  # hardware encoder in pi only supports max 4000 width/height
        description="Width of the live preview stream.",
        json_schema_extra={"computeIntense": True},
    )
    LIVEVIEW_RESOLUTION_HEIGHT: int = Field(
        title="Live Preview Resolution Height",
        default=648,
        ge=500,
        le=2500,  # hardware encoder in pi only supports max 4000 width/height
        description="Height of the live preview stream.",
        json_schema_extra={"computeIntense": True},
    )
    framerate_still_mode: int = Field(
        title="Frame Rate (Photo Mode)",
        default=10,
        ge=5,
        le=30,
        description="Frame rate of the camera when in still capture mode.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    framerate_video_mode: int = Field(
        title="Frame Rate (Video Mode)",
        default=25,
        ge=5,
        le=30,
        description="Frame rate of the camera when in video mode or idle.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    frame_skip_count: int = Field(
        default=2,
        ge=1,
        le=4,
        description="Only every n-th frame is sent to the live preview: 1 = every frame, 2 = every second frame. Higher values save CPU/GPU on the photobooth and on client devices.",
        json_schema_extra={"computeIntense": True, "ui_schema_extra": {"slider": True}},
    )
    optimized_lowlight_short_exposure: bool = Field(
        default=False,
        description="In low light, raise the gain (ISO) before lengthening the exposure time, so moving people don't blur.",
    )
    videostream_quality: Literal["VERY_LOW", "LOW", "MEDIUM", "HIGH", "VERY_HIGH"] = Field(
        title="Live Preview Quality",
        default="MEDIUM",
        description="Lower quality results in less data to be transferred and may reduce load on devices.",
    )
    original_still_quality: int = Field(
        default=90,
        ge=10,
        le=100,
        description="JPEG quality of the original photos saved by Picamera2.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )


class Gphoto2Parameters(BaseModel):
    """Configure different settings when switching between modes."""

    model_config = ConfigDict(title="Gphoto2 Parameters", json_schema_extra=enabled_if(enabled=("name", "value")))

    enabled: bool = Field(
        default=True,
        description="Enable to write this setting to the camera when the mode switches.",
    )
    name: str = Field(
        default="",
        description="The name of the config element. Typical names are 'shutterspeed', 'iso', and manufacturer specific settings like 'eosmoviemode', 'viewfinder'.",
    )
    value: str = Field(
        default="",
        description="The value to set the camera to.",
    )
    note: str = Field(
        default="",
        description="A field just for you to keep track why you chose a setting.",
    )


class GroupCameraGphoto2(BaseModelCamera):
    model_config = ConfigDict(title="Gphoto2")
    backend_type: Literal["Gphoto2"] = "Gphoto2"

    camera_model: str = Field(
        default="",
        description="Only needed to choose between several connected cameras. If empty, the first camera found is used.",
        json_schema_extra={"list_api": "/api/admin/enumerate/cameras/Gphoto2"},
    )
    framerate: int = Field(
        title="Frame Rate",
        default=15,
        ge=5,
        le=25,
        description="How many live preview pictures per second are requested from the camera at most. Lower it to reduce the load, or if the camera reports 'Camera Not Ready' in the logs. Videos use the same pictures, so they get choppy at low values.",
        json_schema_extra={"ui_schema_extra": {"slider": True}, "computeIntense": True},
    )
    parameterset_device_init: list[Gphoto2Parameters] = Field(
        title="Parameters on Startup",
        default=[
            Gphoto2Parameters(name="capturetarget", value="", enabled=False),
            Gphoto2Parameters(name="shutterspeed", value="1/50", enabled=False),
            Gphoto2Parameters(name="iso", value="Auto"),
        ],
    )
    parameterset_standby: list[Gphoto2Parameters] = Field(
        title="Parameters on Standby",
        default=[
            Gphoto2Parameters(name="viewfinder", value="0"),
        ],
    )

    parameterset_video: list[Gphoto2Parameters] = Field(
        title="Parameters for Video",
        default=[
            Gphoto2Parameters(name="viewfinder", value="1"),
        ],
    )

    parameterset_still: list[Gphoto2Parameters] = Field(
        title="Parameters for Photos",
        default=[
            Gphoto2Parameters(name="viewfinder", value="0", note="allows camera to autofocus fast in native mode not contrast mode"),
        ],
    )


if sys.platform == "darwin":
    BackendPyavInputFormat = Literal["auto", "yuyv422", "uyvy422", "nv12"]
else:
    BackendPyavInputFormat = Literal["auto", "mjpeg", "yuyv422", "uyvy422", "nv12"]


class GroupCameraPyav(BaseModelCamera):
    model_config = ConfigDict(title="PyAV")
    backend_type: Literal["WebcamPyav"] = "WebcamPyav"

    device_identifier: str = Field(
        default="0",
        description="Device name (Windows) or index (Linux, Mac) of the webcam.",
        json_schema_extra={"list_api": "/api/admin/enumerate/cameras/WebcamPyav"},
    )

    pixel_format: BackendPyavInputFormat = Field(
        default="auto",
        description="MJPEG is usually preferred. Some cameras (especially virtual cameras) or systems (Mac) do not support it, so you can fall back to uncompressed rawvideo types here.",
        json_schema_extra={"computeIntense": True},
    )

    cam_resolution_width: PositiveInt = Field(
        title="Camera Resolution Width",
        default=1920,
        description="Width of the high-resolution photo.",
    )
    cam_resolution_height: PositiveInt = Field(
        title="Camera Resolution Height",
        default=1080,
        description="Height of the high-resolution photo.",
    )
    cam_framerate: NonNegativeInt = Field(
        title="Frame Rate",
        default=0,
        description="Camera capture frame rate. If 0, the camera's default is used. 25 or 30 are frame rates likely to work.",
    )

    preview_resolution_reduce_factor: Literal[1, 2, 4, 8] = Field(
        default=2,
        description="Scale down the video and live preview resolution by this factor. Higher values save CPU.",
        json_schema_extra={"computeIntense": True},
    )
    frame_skip_count: int = Field(
        default=3,
        ge=1,
        le=8,
        description="Only every n-th frame is sent to the live preview: 1 = every frame, 2 = every second frame. Higher values save CPU/GPU on the photobooth and on client devices.",
        json_schema_extra={"computeIntense": True, "ui_schema_extra": {"slider": True}},
    )


class GroupCameraV4l2(BaseModelCamera):
    model_config = ConfigDict(
        title="V4l2",
        json_schema_extra=enabled_if(
            camera_standby_when_inactive=("camera_standby_when_inactive_time",),
            switch_to_high_resolution_for_stills=("HIRES_CAM_RESOLUTION_WIDTH", "HIRES_CAM_RESOLUTION_HEIGHT", "flush_number_frames_after_switch"),
        ),
    )
    backend_type: Literal["WebcamV4l"] = "WebcamV4l"

    device_identifier: str = Field(
        default="0",
        description="Device identifier (index 0 or 1 or /dev/xxx) of webcam.",
        json_schema_extra={"list_api": "/api/admin/enumerate/cameras/WebcamV4l"},
    )
    pixel_format_fourcc: Literal["MJPG", "YUYV", "YU12"] = Field(
        title="Pixel Format (FourCC)",
        default="MJPG",
        description="MJPEG is usually preferred. Some cameras (especially virtual cameras) do not support it, so you can fall back to uncompressed YUYV here.",
        json_schema_extra={"computeIntense": True},
    )

    CAM_RESOLUTION_WIDTH: PositiveInt = Field(
        title="Camera Resolution Width",
        default=640,
        description="Camera resolution width in normal mode for preview and videos. Low resolution recommended to save resources.",
        json_schema_extra={"computeIntense": True},
    )
    CAM_RESOLUTION_HEIGHT: PositiveInt = Field(
        title="Camera Resolution Height",
        default=480,
        description="Camera resolution height in normal mode for preview and videos. Low resolution recommended to save resources.",
        json_schema_extra={"computeIntense": True},
    )

    framerate: int = Field(
        title="Frame Rate",
        default=15,
        ge=5,
        le=25,
        description="Maximum number of frames per second processed for live preview and video recording. Lower values reduce CPU usage but make motion less smooth.",
        json_schema_extra={"ui_schema_extra": {"slider": True}, "computeIntense": True},
    )

    switch_to_high_resolution_for_stills: bool = Field(
        default=True,
        description="For photos, reopen the camera at the higher resolution below and grab a single frame.",
    )
    HIRES_CAM_RESOLUTION_WIDTH: PositiveInt = Field(
        title="High-Res Resolution Width",
        default=1920,
        description="Width of the high-resolution photo.",
    )
    HIRES_CAM_RESOLUTION_HEIGHT: PositiveInt = Field(
        title="High-Res Resolution Height",
        default=1080,
        description="Height of the high-resolution photo.",
    )
    flush_number_frames_after_switch: int = Field(
        default=2,
        ge=0,
        le=20,
        description="After switching the format to high resolution, the camera might need some frames to adjust to the light again. Use the lowest number of frames that gives the same image as before in preview mode. If too low, images might appear darker or lighter than expected.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )


class GroupCameraDigicamcontrol(BaseModelCamera):
    model_config = ConfigDict(title="Digicamcontrol")

    backend_type: Literal["Digicamcontrol"] = "Digicamcontrol"

    base_url: str = Field(
        title="Base URL",
        default="http://127.0.0.1:5513",
        description="Base URL used to connect to the host running the digiCamControl software. Usually photobooth-app and digiCamControl run on the same computer and no change is needed.",
        json_schema_extra={"list_api": "/api/admin/enumerate/cameras/Digicamcontrol"},
    )


class WigglecamNodes(BaseModel):
    model_config = ConfigDict(title="Wigglecam Node")

    # enable: bool = Field(
    #     default=True,
    #     description="Enable node. Calibration might be invalid if chaning the nodes.",
    # )
    description: str = Field(
        default="",
        description="Description just for you to distinguish the devices.",
    )
    address: str = Field(
        default="0.0.0.0",
        description="Host or IP address to connect to the node.",
    )
    base_port: int = Field(
        default=5550,
        description="Base port to connect to the node.",
    )


class GroupCameraWigglecam(BaseModelCamera):
    model_config = ConfigDict(title="Wigglecam")

    backend_type: Literal["Wigglecam"] = "Wigglecam"

    index_cam_stills: int = Field(
        title="Photo Camera Node",
        default=0,
        description="Index of the node below that captures photos.",
    )
    index_cam_video: int = Field(
        title="Video Camera Node",
        default=0,
        description="Index of the node below that provides live preview and video.",
    )

    devices: list[WigglecamNodes] = Field(
        description="List all nodes to connect to the app. The list is indexed starting at 0, so the first node should have device ID 0. For 4 cameras you need 4 entries with the device IDs 0, 1, 2 and 3.",
        default=[
            WigglecamNodes(description="wiggle0_device-id=0", address="wiggle0"),
            WigglecamNodes(description="wiggle1_device-id=1", address="wiggle1"),
            WigglecamNodes(description="wiggle2_device-id=2", address="wiggle2"),
            WigglecamNodes(description="wiggle3_device-id=3", address="wiggle3"),
        ],
    )


class GroupCameraOlympus(BaseModelCamera):
    model_config = ConfigDict(title="Olympus")
    backend_type: Literal["Olympus"] = "Olympus"

    device_ip: str = Field(
        title="Device IP",
        default="192.168.0.10",
        description="Wi-Fi IP address of the Olympus camera.",
    )
    liveview_port: int = Field(
        title="Live Preview Port",
        default=40000,
        description="Local UDP port used for the RTP live preview stream.",
    )
    capture_timeout: float = Field(
        default=15.0,
        description="Maximum time to poll for the new image to appear after capture (seconds).",
    )
    download_timeout: float = Field(
        default=20.0,
        ge=1.0,
        description="Maximum time to download the image from the camera (seconds). Increase this for slow Wi-Fi transfers. The overall capture time is still limited.",
    )
    camera_settle_after_capture: float = Field(
        default=1.0,
        ge=0.0,
        description="Pause after a photo before the live preview resumes (seconds). Keep it short (0.5-1s) so the next shot can be framed quickly.",
    )


BackendsBase = GroupCameraVirtual | GroupCameraPyav | GroupCameraWigglecam
BackendsLinux = GroupCameraPicamera2 | GroupCameraV4l2 | GroupCameraGphoto2 | GroupCameraOlympus
BackendsWindows = GroupCameraDigicamcontrol
BackendsDarwin = GroupCameraGphoto2
if sys.platform == "win32":
    BackendsPlatform = BackendsBase | BackendsWindows
elif sys.platform == "linux":
    BackendsPlatform = BackendsBase | BackendsLinux
elif sys.platform == "darwin":
    BackendsPlatform = BackendsBase | BackendsDarwin
else:
    BackendsPlatform = BackendsBase

BACKEND_TYPES: list[str] = [backend.model_fields["backend_type"].default for backend in get_args(BackendsPlatform)]


class GroupBackend(BaseModel):
    """
    Choose backends for still images/high quality images captured on main backend.
    If the livepreview is enabled, the video is captured from live backend (if configured)
    or main backend.
    """

    model_config = ConfigDict(title="Camera Configuration", json_schema_extra=enabled_if(enabled=("backend_config",)))

    enabled: bool = Field(
        title="Load and start backend",
        default=True,
        description="Selected device will be loaded and started.",
    )

    description: str = Field(default="backend default name")

    backend_config: BackendsPlatform = Field(title="Backend Settings", discriminator="backend_type")
    id: ConfigId = Field(title="ID", json_schema_extra={"ui_schema_extra": {"config_id": True}})


_DEFAULT_ID = "Virtual0"
_ROLES = ("stills", "video", "multicam")
_REFERENCE: dict[str, Any] = {
    "ui_schema_extra": {
        "reference": {
            "source": "group_backends",
            "value": "id",
            "label": "description",
            "secondary_label": "backend_config.backend_type",
            "enabled": "enabled",
        }
    }
}


class GroupCameras(BaseModel):
    """
    Choose backends for still images/high quality images captured on main backend.
    If the livepreview is enabled, the video is captured from live backend (if configured)
    or main backend.
    """

    model_config = ConfigDict(title="Camera Configurations")

    enable_livestream: bool = Field(
        title="Enable Live Preview",
        default=True,
        description="Enable live preview (if possible)",
    )
    retry_capture: int = Field(
        title="Capture Attempts",
        default=3,
        ge=1,
        le=5,
        description="Number of attempts to get a picture from the camera.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    countdown_camera_capture_offset: float = Field(
        default=0.2,
        multiple_of=0.05,
        ge=0,
        le=20,
        description="Trigger the camera this many seconds before the countdown reaches 0, to compensate for camera delay. 0 triggers exactly at 0.",
    )
    audio_delay: int = Field(
        title="Audio Delay",
        default=0,
        ge=-500,
        le=1000,
        description="Delays the audio of videos by this many milliseconds. Increase it if you hear something before you see it, because the camera delivers its pictures later than the microphone.",
    )

    backend_stills_id: ConfigId = Field(
        default=_DEFAULT_ID,
        title="Photos",
        description="Choose the camera that captures photos, including individual shots for collages and animations.",
        json_schema_extra=_REFERENCE,
    )
    backend_video_id: ConfigId = Field(
        default=_DEFAULT_ID,
        title="Video and live preview",
        description="Choose the camera that provides the live preview and records videos.",
        json_schema_extra=_REFERENCE,
    )
    backend_multicam_id: ConfigId = Field(
        default=_DEFAULT_ID,
        title="Multicam",
        description="Choose the backend that captures multiple views for wigglegrams. If you do not use multicam, you can select the same camera as for still images.",
        json_schema_extra=_REFERENCE,
    )

    group_backends: list[GroupBackend] = Field(
        json_schema_extra=new_item_default(GroupBackend(id=_DEFAULT_ID, backend_config=GroupCameraVirtual()), exclude={"id"}),
        default=[GroupBackend(id=_DEFAULT_ID, description="virtual camera", backend_config=GroupCameraVirtual())],
        description="Configure the cameras here. A single camera can serve multiple roles.",
        title="Camera Backends",
    )

    def save_issues(self) -> Iterator[SaveIssue]:
        ids = {backend.id for backend in self.group_backends}
        if len(ids) != len(self.group_backends):
            yield SaveIssue(("group_backends",), messages.CAMERA_BACKEND_IDS_UNIQUE)
        enabled = {backend.id for backend in self.group_backends if backend.enabled}
        if not enabled:
            yield SaveIssue(("group_backends",), messages.CAMERA_BACKEND_NONE_ENABLED)
            return
        for role in _ROLES:
            field = f"backend_{role}_id"
            if getattr(self, field) not in enabled:
                yield SaveIssue((field,), messages.CAMERA_BACKEND_NOT_ENABLED, (("group_backends",),))
