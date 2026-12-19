"""
AppConfig class providing central config

"""

import sys
from collections.abc import Iterator
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, PositiveInt, TypeAdapter, model_validator

from ..baseconfig import SaveIssue, new_item_default
from ..config_id import ConfigId, new_config_id

Orientation = Literal["1: 0°", "2: 0° mirrored", "3: 180°", "4: 180° mirrored", "5: 90°", "6: 90° mirrored", "7: 270°", "8: 270° mirrored"]


class BaseModelCamera(BaseModel):
    orientation: Orientation = Field(
        default="1: 0°",
        description="Choose the orientation of the camera. 0° is default orientation and applies no adjustment. The orientation will be set in the EXIF data so transformations are applied lossless.",
    )

    camera_standby_when_inactive: bool = Field(
        default=True,
        description="When enabled, the app tries to disable the cameras livestream when no livestream is requested. It helps to avoid sensor overheating for older cameras by setting viewfinder=0.",
    )
    camera_standby_when_inactive_time: int = Field(
        default=30,
        ge=10,
        le=300,
        description="Delay after which the livestream is considered as inactive and camera should idle.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )


class GroupCameraVirtual(BaseModelCamera):
    model_config = ConfigDict(title="VirtualCamera")
    backend_type: Literal["VirtualCamera"] = "VirtualCamera"

    framerate: int = Field(
        default=15,
        ge=5,
        le=30,
        description="Reduce the framerate to save cpu/gpu on device displaying the live preview",
        json_schema_extra={"ui_schema_extra": {"slider": True}, "computeIntense": True},
    )
    emulate_hires_static_still: bool = Field(
        default=False,
        description="Deliver high-resolution still image instead the demovideo. Useful to test the processing times by emulating hires cameras.",
    )
    emulate_multicam_capture_devices: int = Field(
        default=4,
        ge=2,
        le=20,
        description="Number of emulated cameras when asking for synchronized capture for wigglegrams.",
    )


class GroupCameraPicamera2(BaseModelCamera):
    model_config = ConfigDict(title="Picamera2")
    backend_type: Literal["Picamera2"] = "Picamera2"

    camera_num: NonNegativeInt = Field(
        default=0,
        description="Camera number. Usually 0 or 1.",
    )
    CAPTURE_CAM_RESOLUTION_WIDTH: PositiveInt = Field(
        default=4608,
        description="camera resolution width to capture high resolution photo",
    )
    CAPTURE_CAM_RESOLUTION_HEIGHT: PositiveInt = Field(
        default=2592,
        description="camera resolution height to capture high resolution photo",
    )
    PREVIEW_CAM_RESOLUTION_WIDTH: int = Field(
        default=2304,
        ge=500,
        le=3500,  # hardware encoder in pi only supports max 4000 width/height
        description="camera resolution width to capture live video",
    )
    PREVIEW_CAM_RESOLUTION_HEIGHT: int = Field(
        default=1296,
        ge=500,
        le=2500,  # hardware encoder in pi only supports max 4000 width/height
        description="camera resolution height to capture live video",
    )
    LIVEVIEW_RESOLUTION_WIDTH: int = Field(
        default=1152,
        ge=500,
        le=3500,  # hardware encoder in pi only supports max 4000 width/height
        description="actual resolution width for liveview stream",
        json_schema_extra={"computeIntense": True},
    )
    LIVEVIEW_RESOLUTION_HEIGHT: int = Field(
        default=648,
        ge=500,
        le=2500,  # hardware encoder in pi only supports max 4000 width/height
        description="actual resolution height for liveview stream",
        json_schema_extra={"computeIntense": True},
    )
    framerate_still_mode: int = Field(
        default=10,
        ge=5,
        le=30,
        description="Framerate of the camera when in still capture mode.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    framerate_video_mode: int = Field(
        default=25,
        ge=5,
        le=30,
        description="Framerate of the camera when in video mode or idle.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    frame_skip_count: int = Field(
        default=2,
        ge=1,
        le=4,
        description="Reduce the framerate_video_mode by frame_skip_count to save cpu/gpu on producing device as well as client devices. Choose 1 to emit every produced frame.",
        json_schema_extra={"computeIntense": True, "ui_schema_extra": {"slider": True}},
    )
    optimized_lowlight_short_exposure: bool = Field(
        default=False,
        description="Raise AnalogueGain(=ISO) preferred before longer shutter times to avoid unsharp capture of moving people.",
    )
    videostream_quality: Literal["VERY_LOW", "LOW", "MEDIUM", "HIGH", "VERY_HIGH"] = Field(
        default="MEDIUM",
        description="Lower quality results in less data to be transferred and may reduce load on devices.",
    )
    original_still_quality: int = Field(
        default=90,
        ge=10,
        le=100,
        description="Picamera produces original files, this is the quality for the JPG.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )


class Gphoto2Parameters(BaseModel):
    """Configure different settings when switching between modes."""

    model_config = ConfigDict(title="Gphoto2 Parameters")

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

    parameterset_device_init: list[Gphoto2Parameters] = Field(
        default=[
            Gphoto2Parameters(name="capturetarget", value="", enabled=False),
            Gphoto2Parameters(name="shutterspeed", value="1/50", enabled=False),
            Gphoto2Parameters(name="iso", value="Auto"),
        ],
    )
    parameterset_standby: list[Gphoto2Parameters] = Field(
        default=[
            Gphoto2Parameters(name="viewfinder", value="0"),
        ],
    )

    parameterset_video: list[Gphoto2Parameters] = Field(
        default=[
            Gphoto2Parameters(name="viewfinder", value="1"),
        ],
    )

    parameterset_still: list[Gphoto2Parameters] = Field(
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
        default="Insta360 Link 2C",
        description="Device name (Windows) or index (Linux, Mac) of the webcam.",
        json_schema_extra={"list_api": "/api/admin/enumerate/usbcameras"},
    )

    pixel_format: BackendPyavInputFormat = Field(
        default="auto",
        description="mjpeg is preferred usually. Some cameras (especially virtual cameras) or systems (Mac) do not support MJPG, so you can fall back to uncompressed rawvideo types here.",
        json_schema_extra={"computeIntense": True},
    )

    cam_resolution_width: PositiveInt = Field(
        default=1920,
        description="camera resolution width to capture high resolution photo",
    )
    cam_resolution_height: PositiveInt = Field(
        default=1080,
        description="camera resolution height to capture high resolution photo",
    )
    cam_framerate: NonNegativeInt = Field(
        default=0,
        description="Camera capture framerate. If 0, the cameras default is used. 25 or 30 are framerates likely to work.",
    )

    preview_resolution_reduce_factor: Literal[1, 2, 4, 8] = Field(
        default=2,
        description="Reduce the video and permanent livestream by this factor. Raise the factor to save CPU.",
        json_schema_extra={"computeIntense": True},
    )
    frame_skip_count: int = Field(
        default=3,
        ge=1,
        le=8,
        description="Reduce the framerate_video_mode by frame_skip_count to save cpu/gpu on producing device as well as client devices. Choose 1 to emit every produced frame.",
        json_schema_extra={"computeIntense": True, "ui_schema_extra": {"slider": True}},
    )


class GroupCameraV4l2(BaseModelCamera):
    model_config = ConfigDict(title="V4l2")
    backend_type: Literal["WebcamV4l"] = "WebcamV4l"

    device_identifier: str = Field(
        default="0",
        description="Device identifier (index 0 or 1 or /dev/xxx) of webcam.",
        json_schema_extra={"list_api": "/api/admin/enumerate/usbcameras"},
    )
    pixel_format_fourcc: Literal["MJPG", "YUYV", "YU12"] = Field(
        default="MJPG",
        description="MJPG is preferred usually. Some cameras (especially virtual cameras) do not support MJPG, so you can fall back to uncompressed YUYV here.",
        json_schema_extra={"computeIntense": True},
    )

    CAM_RESOLUTION_WIDTH: PositiveInt = Field(
        default=640,
        description="Camera resolution width in normal mode for preview and videos. Low resolution recommended to save resources.",
        json_schema_extra={"computeIntense": True},
    )
    CAM_RESOLUTION_HEIGHT: PositiveInt = Field(
        default=480,
        description="Camera resolution width in normal mode for preview and videos. Low resolution recommended to save resources.",
        json_schema_extra={"computeIntense": True},
    )

    switch_to_high_resolution_for_stills: bool = Field(
        default=True,
        description="Enable to close camera, switch to higher resolution and grab one frame with below configuration. Resolution used for stills.",
    )
    HIRES_CAM_RESOLUTION_WIDTH: PositiveInt = Field(
        default=1920,
        description="camera resolution width to capture high resolution photo",
    )
    HIRES_CAM_RESOLUTION_HEIGHT: PositiveInt = Field(
        default=1080,
        description="camera resolution height to capture high resolution photo",
    )
    flush_number_frames_after_switch: int = Field(
        default=2,
        ge=0,
        le=20,
        description="After switching the format, to high resolution, the camera might need some frames to accomodate to the light again. Use the lowest numer of frames that gives the same image as before in preview mode. If too low, images might apper darker or lighter than expected.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )


class GroupCameraDigicamcontrol(BaseModelCamera):
    model_config = ConfigDict(title="Digicamcontrol")

    backend_type: Literal["Digicamcontrol"] = "Digicamcontrol"

    base_url: str = Field(
        default="http://127.0.0.1:5513",
        description="Base URL used to connect to the host running the digicamcontrol software. Usually photobooth-app and digicamcontrol are on the same computer and no adjustmend needed.",
    )


class WigglecamNodes(BaseModel):
    model_config = ConfigDict(title="Each camera is hooked to a node.")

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
        default=0,
        description="Index of one node below to capture stills.",
    )
    index_cam_video: int = Field(
        default=0,
        description="Index of one backend below to capture live preview and video.",
    )

    devices: list[WigglecamNodes] = Field(
        description="List all nodes to connect to the app. The list is considered as indexed list starting at 0. So the first node should have device_id=0. For 4 cameras you end up with 4 entries in the list and need to assign them device_id's 0,1,2,3.",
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
        default="192.168.0.10",
        description="Wi-Fi IP address of the Olympus camera.",
    )
    liveview_port: int = Field(
        default=40000,
        description="Local UDP port used for the RTP LiveView stream.",
    )
    capture_timeout: float = Field(
        default=15.0,
        description="Maximum time to poll for the new image to appear after capture (seconds).",
    )
    download_timeout: float = Field(
        default=20.0,
        ge=1.0,
        description="Maximum time to download the image from the camera (seconds). Increase this for slow Wi-Fi transfers; the total capture time remains bounded by the backend wait timeout.",
    )
    camera_settle_after_capture: float = Field(
        default=1.0,
        ge=0.0,
        description="Stabilization time after a photo before resuming the live stream (seconds). Keep it short (0.5-1s) to resume the actual stream and frame the next shot; the download already waits for a frame.",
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


class GroupBackend(BaseModel):
    """
    Choose backends for still images/high quality images captured on main backend.
    If the livepreview is enabled, the video is captured from live backend (if configured)
    or main backend.
    """

    model_config = ConfigDict(title="Camera Configuration")

    enabled: bool = Field(
        title="Load and start backend",
        default=True,
        description="Selected device will be loaded and started.",
    )

    description: str = Field(default="backend default name")

    backend_config: BackendsPlatform = Field(discriminator="backend_type")
    id: ConfigId = Field(json_schema_extra={"ui_schema_extra": {"config_id": True}})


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
        default=True,
        description="Enable livestream (if possible)",
    )
    retry_capture: int = Field(
        default=3,
        ge=1,
        le=5,
        description="Number of attempts to gather a picture from backend.",
        json_schema_extra={"ui_schema_extra": {"slider": True}},
    )
    countdown_camera_capture_offset: float = Field(
        default=0.2,
        multiple_of=0.05,
        ge=0,
        le=20,
        description="Trigger camera capture by offset earlier (in seconds). 0 trigger exactly when countdown is 0. Use to compensate for delay in camera processing for better UX.",
    )

    backend_stills_id: ConfigId = Field(
        default=_DEFAULT_ID,
        title="Still images",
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

    @model_validator(mode="before")
    @classmethod
    def migrate_indices(cls, data: Any) -> Any:
        if not isinstance(data, dict) or any(f"backend_{role}_id" in data for role in _ROLES):
            return data
        if "group_backends" not in data and not any(f"index_backend_{role}" in data for role in _ROLES):
            return data

        # The old acquisition service indexed only enabled entries, in list order.
        data = data.copy()
        entries = data.get("group_backends")
        active = [_DEFAULT_ID]
        used = {_DEFAULT_ID}
        if isinstance(entries, list):
            used.update(entry["id"] for entry in entries if isinstance(entry, dict) and isinstance(entry.get("id"), str))
            active = []
            migrated = []
            for index, entry in enumerate(entries):
                if isinstance(entry, dict):
                    entry = entry.copy()
                    if "id" not in entry:
                        entry["id"] = new_config_id(used, migration_seed=f"camera-{index}")
                        used.add(entry["id"])
                    if TypeAdapter(bool).validate_python(entry.get("enabled", True)):
                        active.append(entry["id"])
                elif isinstance(entry, GroupBackend):
                    used.add(entry.id)
                    if entry.enabled:
                        active.append(entry.id)
                migrated.append(entry)
            data["group_backends"] = migrated

        for role in _ROLES:
            index = TypeAdapter(int).validate_python(data.pop(f"index_backend_{role}", 0))
            # Leave invalid legacy references unresolved so the editor can repair them.
            data[f"backend_{role}_id"] = active[index] if 0 <= index < len(active) else new_config_id(used, migration_seed=f"missing-{role}")
        return data

    def save_issues(self) -> Iterator[SaveIssue]:
        ids = {backend.id for backend in self.group_backends}
        if len(ids) != len(self.group_backends):
            yield SaveIssue(("group_backends",), "Camera backend IDs must be unique.")
        enabled = {backend.id for backend in self.group_backends if backend.enabled}
        if not enabled:
            yield SaveIssue(("group_backends",), "Enable at least one camera backend.")
            return
        for role in _ROLES:
            field = f"backend_{role}_id"
            if getattr(self, field) not in enabled:
                yield SaveIssue((field,), "Choose an enabled camera backend.", (("group_backends",),))
