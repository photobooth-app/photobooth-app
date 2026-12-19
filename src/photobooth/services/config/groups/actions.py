import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, FilePath, NonNegativeFloat, PositiveInt, model_validator
from pydantic_extra_types.color import Color

from ..baseconfig import SaveIssue, new_item_default
from ..models.frameoverlay import FrameOverlay
from ..models.models import AnimationMergeDefinition, CanvasElement, CollageMergeDefinition, ImageElementConfig, PluginFilters, TextElementConfig
from ..models.trigger import GpioTrigger, KeyboardTrigger, Trigger, UiTrigger
from ..models.watermark import Watermark
from ..serializer import HexColor

logger = logging.getLogger(__name__)


def migrate_legacy_texts(data: Any, key_map: dict[str, str]) -> Any:
    """Move legacy text keys to the canvas elements keys. Texts in legacy configs have no type, so it's set explicitly."""
    if not isinstance(data, dict):
        return data

    data = dict(data)
    for old_key, new_key in key_map.items():
        if old_key not in data:
            continue

        old_value = data.pop(old_key)
        if new_key in data:
            continue  # new key wins if both are present

        if isinstance(old_value, list):
            old_value = [{"type": "text", **entry} if isinstance(entry, dict) else entry for entry in old_value]
            if any(isinstance(entry, dict) and entry.get("rotate", 0) != 0 for entry in old_value):
                logger.warning(
                    f"migrated legacy '{old_key}' to '{new_key}'. Rotated texts now rotate around their own center "
                    "instead of the canvas center, please check their position."
                )

        data[new_key] = old_value

    return data


class SingleImageJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for single captures")

    countdown_capture: float = Field(
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds, when user starts a capture process.",
    )


class MultiImageJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for multiple captures")

    countdown_capture: float = Field(
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds, when user starts a capture process",
    )
    countdown_capture_second_following: float = Field(
        default=1.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds, used for second and following captures for collages",
    )

    ask_approval_each_capture: bool = Field(
        default=False,
        description="Stop after every capture to ask user if he would like to continue or redo the capture. If disabled captures are granted as approved always.",
    )
    approve_autoconfirm_timeout: NonNegativeFloat = Field(
        default=15.0,
        description="If user is required to approve collage captures, after this timeout, the job continues and user confirmation is assumed.",
    )

    show_individual_captures_in_gallery: bool = Field(
        default=False,
        description="Show individual captures in the gallery. Hidden captures are still stored in the data folder. (Note: changing this setting will not change visibility of already captured images).",
    )


class VideoJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for video captures")

    countdown_capture: float = Field(
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds, when user starts a capture process.",
    )


class MulticameraJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for wigglegram-multicamera captures")

    countdown_capture: float = Field(
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds, when user starts a capture process.",
    )

    show_individual_captures_in_gallery: bool = Field(
        default=False,
        description="Show individual captures in the gallery. Hidden captures are still stored in the data folder. (Note: changing this setting will not change visibility of already captured images).",
    )


def _element_issues(field: str, elements: list[CanvasElement]) -> Iterator[SaveIssue]:
    for index, element in enumerate(elements):
        if isinstance(element, ImageElementConfig):
            if not element.image:
                yield SaveIssue((field, index, "image"), "Choose an image for this element.", ((field + "_enable",),))
        elif element.text and not element.font:
            yield SaveIssue((field, index, "font"), "Choose a font for this text.", ((field + "_enable",), (field, index, "text")))


def _watermark_issues(watermark: Watermark) -> Iterator[SaveIssue]:
    if watermark.enable and not watermark.image:
        yield SaveIssue(("watermark", "image"), "Choose a watermark image or disable the watermark.", (("watermark", "enable"),))


class SingleImageProcessing(BaseModel):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Single captures processing after capture")

    remove_background: bool = Field(
        json_schema_extra={"computeIntense": True},
        default=False,
        description="Use AI to remove the background from the captured image. Results may vary. There are different models available in the mediaprocessing section.",
    )

    fill_background_enable: bool = Field(
        default=False,
        description="Apply solid color background to captured image (useful only if image is extended or background removed)",
    )
    fill_background_color: HexColor = Field(
        default=Color("#2D68C4"),
        description="Solid color used to fill background.",
    )
    img_background_enable: bool = Field(
        default=False,
        description="Add image from file to background (useful only if image is extended or background removed)",
    )
    img_background_file: FilePath | None = Field(
        default=None,
        description="Image file to use as background filling transparent area. File needs to be located in working directory/userdata/*",
        json_schema_extra={"list_api": "/api/admin/enumerate/userfiles"},
    )

    image_filter: PluginFilters = Field(default=PluginFilters("original"))

    img_frame: FrameOverlay = Field(
        default=FrameOverlay(
            enable=False,
            image=None,
            mirror_effect=False,
        ),
    )

    elements_enable: bool = Field(
        default=False,
        description="General enable apply texts and images below.",
    )
    elements: list[CanvasElement] = Field(
        default=[],
        description="Texts and images (like logos or watermarks) to overlay on images after capture. Elements are drawn in list order, later elements on top. Pos_x/Pos_y is the element's top-left corner in pixel starting 0/0 at top-left in image. Rotation is around the element's center. Files need to be located in working directory/userdata/*",
    )
    watermark: Watermark = Field(default=Watermark())

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_texts(cls, data: Any) -> Any:
        return migrate_legacy_texts(data, {"texts_enable": "elements_enable", "texts": "elements"})

    def save_issues(self) -> Iterator[SaveIssue]:
        if self.img_background_enable and not self.img_background_file:
            yield SaveIssue(("img_background_file",), "Choose a background image or disable the background.", (("img_background_enable",),))
        if self.img_frame.enable and not self.img_frame.image:
            yield SaveIssue(("img_frame", "image"), "Choose a frame image or disable the frame.", (("img_frame", "enable"),))
        if self.elements_enable:
            yield from _element_issues("elements", self.elements)
        yield from _watermark_issues(self.watermark)


def _capture_issues(processing: "CollageProcessing | AnimationProcessing") -> Iterator[SaveIssue]:
    if not any(slot.predefined_image is None for slot in processing.merge_definition):
        yield SaveIssue(("merge_definition",), "Add at least one camera capture without a predefined image.")


class CollageProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Collage processing")

    ## phase 1 per capture application on collage also. settings taken from PipelineImage if needed

    capture_remove_background: bool = Field(
        json_schema_extra={"computeIntense": True},
        default=False,
        description="Use AI to remove the background from the captured image. Results may vary. There are different models available in the mediaprocessing section.",
    )

    capture_fill_background_enable: bool = Field(
        default=False,
        description="Apply solid color background to captured image (useful only if image is extended or background removed)",
    )
    capture_fill_background_color: HexColor = Field(
        default=Color("#2D68C4"),
        description="Solid color used to fill background.",
    )
    capture_img_background_enable: bool = Field(
        default=False,
        description="Add image from file to background (useful only if image is extended or background removed)",
    )
    capture_img_background_file: FilePath | None = Field(
        default=None,
        description="Image file to use as background filling transparent area. File needs to be located in working directory/userdata/*",
        json_schema_extra={"list_api": "/api/admin/enumerate/userfiles"},
    )

    ## phase 2 per collage settings.

    canvas_width: PositiveInt = Field(
        default=1920,
        description="Width (X) in pixel of collage image. The higher the better the quality but also longer time to process. All processes keep aspect ratio.",
    )
    canvas_height: PositiveInt = Field(
        default=1280,
        description="Height (Y) in pixel of collage image. The higher the better the quality but also longer time to process. All processes keep aspect ratio.",
    )
    merge_definition: list[CollageMergeDefinition] = Field(
        description="How to arrange single images in the collage. Pos_x/Pos_y measure in pixel starting 0/0 at top-left in image. Width/Height in pixels. Aspect ratio is kept always. Predefined image files are used instead a camera capture. File needs to be located in working directory/userdata/*",
    )
    canvas_fill_background_enable: bool = Field(
        default=False,
        description="Apply solid color background to collage",
    )
    canvas_fill_background_color: HexColor = Field(
        default=Color("#2e6f40"),
        description="Solid color used to fill background.",
    )
    canvas_img_background_enable: bool = Field(
        default=False,
        description="Add image from file to background.",
    )
    canvas_img_background_file: FilePath | None = Field(
        default=None,
        description="Image file to use as background filling transparent area. File needs to be located in userdata/*",
        json_schema_extra={"list_api": "/api/admin/enumerate/userfiles"},
    )
    canvas_img_front_enable: bool = Field(
        default=False,
        description="Overlay image on canvas image.",
    )
    canvas_img_front_file: FilePath | None = Field(
        default=None,
        description="Image file to paste on top over photos and backgrounds. Photos are visible only through transparant parts. Image needs to be transparent (PNG). File needs to be located in working directory/userdata/*",
        json_schema_extra={"list_api": "/api/admin/enumerate/userfiles"},
    )
    canvas_elements_enable: bool = Field(
        default=False,
        description="General enable apply texts and images below.",
    )
    canvas_elements: list[CanvasElement] = Field(
        default=[],
        description="Texts and images (like logos or watermarks) to overlay on final collage. Elements are drawn in list order, later elements on top. Pos_x/Pos_y is the element's top-left corner in pixel starting 0/0 at top-left in image. Rotation is around the element's center. Files need to be located in working directory/userdata/*",
    )
    watermark: Watermark = Field(default=Watermark())

    @model_validator(mode="before")
    @classmethod
    def migrate_legacy_texts(cls, data: Any) -> Any:
        return migrate_legacy_texts(data, {"canvas_texts_enable": "canvas_elements_enable", "canvas_texts": "canvas_elements"})

    @classmethod
    def new_collage(cls) -> "CollageProcessing":
        collage = cls(merge_definition=[])
        collage.merge_definition.append(CollageMergeDefinition(pos_x=0, pos_y=0, width=collage.canvas_width, height=collage.canvas_height))
        return collage

    def save_issues(self) -> Iterator[SaveIssue]:
        yield from _capture_issues(self)
        if self.capture_img_background_enable and not self.capture_img_background_file:
            yield SaveIssue(
                ("capture_img_background_file",),
                "Choose a capture background image or disable the background.",
                (("capture_img_background_enable",),),
            )
        if self.canvas_img_background_enable and not self.canvas_img_background_file:
            yield SaveIssue(
                ("canvas_img_background_file",), "Choose a canvas background image or disable the background.", (("canvas_img_background_enable",),)
            )
        if self.canvas_img_front_enable and not self.canvas_img_front_file:
            yield SaveIssue(("canvas_img_front_file",), "Choose a foreground image or disable the foreground.", (("canvas_img_front_enable",),))
        if self.canvas_elements_enable:
            yield from _element_issues("canvas_elements", self.canvas_elements)
        yield from _watermark_issues(self.watermark)


class AnimationProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Process animated images processing after capture")

    ## phase 2 per collage settings.

    canvas_width: PositiveInt = Field(
        default=1500,
        description="Width (X) in pixel for the resulting animated image. The higher the better the quality but also longer time to process. All processes keep aspect ratio.",
    )
    canvas_height: PositiveInt = Field(
        default=900,
        description="Height (Y) in pixel for the resulting animated image. The higher the better the quality but also longer time to process. All processes keep aspect ratio.",
    )
    merge_definition: list[AnimationMergeDefinition] = Field(
        default=[],
        description="Sequence captures and predefined images to line up in the resulting animated image. Predefined images are used instead a camera capture. File needs to be located in working directory/userdata/*",
    )

    def save_issues(self) -> Iterator[SaveIssue]:
        yield from _capture_issues(self)


class VideoProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Video Processing")

    video_duration: PositiveInt = Field(
        default=5,
        description="Maximum duration of the video. Users can stop earlier or capture is automatically stopped after set time.",
    )
    boomerang: bool = Field(
        default=False,
        description="Create boomerang videos, the video is replayed reverse automatically.",
    )
    boomerang_speed: float = Field(
        default=1,
        ge=0.5,
        le=2,
        description="Speed up the resulting boomerang. 1 is normal speed, 2 is double.",
    )
    video_framerate: int = Field(
        default=25,
        ge=1,
        le=30,
        description="Video framerate (frames per second).",
    )


class MulticameraProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Wigglegram-multicamera processing")

    duration: int = Field(
        default=125,
        ge=100,
        le=500,
        description="Duration of each frame in milliseconds. Wigglegrams look good usually between 100-200ms duration.",
    )
    image_filter: PluginFilters = Field(
        default=PluginFilters("original"),
    )


t_JOBCONTROL = TypeVar("t_JOBCONTROL")
t_PROCESSING = TypeVar("t_PROCESSING")


class BaseConfigurationSet(BaseModel, Generic[t_JOBCONTROL, t_PROCESSING]):
    name: str = Field(
        default="default action",
        description="Name to identify, only used for display in admin center.",
    )

    jobcontrol: t_JOBCONTROL
    processing: t_PROCESSING
    trigger: Trigger


class SingleImageConfigurationSet(BaseConfigurationSet[SingleImageJobControl, SingleImageProcessing]):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Postprocess single captures")


class CollageConfigurationSet(BaseConfigurationSet[MultiImageJobControl, CollageProcessing]):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Postprocess collage captures")


class AnimationConfigurationSet(BaseConfigurationSet[MultiImageJobControl, AnimationProcessing]):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Postprocess animation captures")


class VideoConfigurationSet(BaseConfigurationSet[VideoJobControl, VideoProcessing]):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Postprocess video captures")


class MulticameraConfigurationSet(BaseConfigurationSet[MulticameraJobControl, MulticameraProcessing]):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(title="Postprocess multicamera captures")


class GroupActions(BaseModel):
    """
    Configure actions like capture photo, video, collage and animations.
    """

    model_config = ConfigDict(title="Actions configuration")

    image: list[SingleImageConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            SingleImageConfigurationSet(
                name="Image",
                jobcontrol=SingleImageJobControl(),
                processing=SingleImageProcessing(),
                trigger=Trigger(ui_trigger=UiTrigger(title="Image", icon="photo_camera")),
            )
        ),
        default=[
            SingleImageConfigurationSet(
                jobcontrol=SingleImageJobControl(),
                processing=SingleImageProcessing(
                    remove_background=True,
                    img_background_enable=True,
                    img_background_file=Path("userdata/demoassets/backgrounds/background.jpg"),
                    img_frame=FrameOverlay(
                        enable=True,
                        image=Path("userdata/demoassets/frames/frame_image_photobooth-app.png"),
                        mirror_effect=False,
                    ),
                    elements_enable=True,
                    elements=[
                        TextElementConfig(
                            text="Visit photobooth-app.org and build yours!",  # use {date} and {time} to add dynamic texts; cannot use in default because tests will fail that compare images
                            pos_x=1300,
                            pos_y=1250,
                            rotate=0,
                            font_size=30,
                            color=Color("#333333"),
                        )
                    ],
                ),
                trigger=Trigger(
                    ui_trigger=UiTrigger(title="Image", icon="photo_camera"),
                    gpio_trigger=GpioTrigger(pin="27"),
                    keyboard_trigger=KeyboardTrigger(keycode="i"),
                ),
            ),
        ],
        description="Capture single images.",
    )

    collage: list[CollageConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            CollageConfigurationSet(
                name="Collage",
                jobcontrol=MultiImageJobControl(),
                processing=CollageProcessing.new_collage(),
                trigger=Trigger(ui_trigger=UiTrigger(title="Collage", icon="dashboard")),
            )
        ),
        default=[
            CollageConfigurationSet(
                jobcontrol=MultiImageJobControl(
                    ask_approval_each_capture=True,
                    show_individual_captures_in_gallery=True,
                ),
                processing=CollageProcessing(
                    capture_remove_background=True,
                    capture_fill_background_enable=True,
                    capture_fill_background_color=Color("#ffffff"),
                    canvas_width=1920,
                    canvas_height=1280,
                    merge_definition=[
                        CollageMergeDefinition(
                            description="left",
                            pos_x=160,
                            pos_y=220,
                            width=510,
                            height=725,
                            rotate=0,
                            image_filter=PluginFilters("FilterPilgram2.earlybird"),
                        ),
                        CollageMergeDefinition(
                            description="middle predefined",
                            pos_x=705,
                            pos_y=66,
                            width=510,
                            height=725,
                            rotate=0,
                            predefined_image=Path("userdata/demoassets/predefined_images/photobooth-collage-predefined-image.png"),
                            image_filter=PluginFilters("original"),
                        ),
                        CollageMergeDefinition(
                            description="right",
                            pos_x=1245,
                            pos_y=220,
                            width=510,
                            height=725,
                            rotate=0,
                            image_filter=PluginFilters("FilterPilgram2.reyes"),
                        ),
                    ],
                    canvas_img_front_enable=True,
                    canvas_img_front_file=Path("userdata/demoassets/frames/pixabay-poster-2871536_1920.png"),
                    canvas_elements_enable=True,
                    canvas_elements=[
                        TextElementConfig(
                            text="Have a nice day :)",
                            pos_x=200,
                            pos_y=1100,
                            rotate=1,
                            color=Color("#333333"),
                        )
                    ],
                ),
                trigger=Trigger(
                    ui_trigger=UiTrigger(title="Collage", icon="auto_awesome_mosaic"),
                    gpio_trigger=GpioTrigger(pin="22"),
                    keyboard_trigger=KeyboardTrigger(keycode="c"),
                ),
            )
        ],
        description="Capture collages consist of one or more still images.",
    )

    animation: list[AnimationConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            AnimationConfigurationSet(
                name="Animation",
                jobcontrol=MultiImageJobControl(),
                processing=AnimationProcessing(merge_definition=[AnimationMergeDefinition(), AnimationMergeDefinition()]),
                trigger=Trigger(ui_trigger=UiTrigger(title="Animation", icon="animation")),
            )
        ),
        default=[
            AnimationConfigurationSet(
                jobcontrol=MultiImageJobControl(
                    ask_approval_each_capture=False,
                    show_individual_captures_in_gallery=False,
                    countdown_capture_second_following=0.5,
                ),
                processing=AnimationProcessing(
                    canvas_width=1500,
                    canvas_height=900,
                    merge_definition=[
                        AnimationMergeDefinition(image_filter=PluginFilters("FilterPilgram2.crema")),
                        AnimationMergeDefinition(image_filter=PluginFilters("FilterPilgram2.inkwell")),
                        AnimationMergeDefinition(),
                        AnimationMergeDefinition(),
                        AnimationMergeDefinition(
                            duration=4000,
                            image_filter=PluginFilters("original"),
                            predefined_image=Path("userdata/demoassets/predefined_images/photobooth-gif-animation-predefined-image.png"),
                        ),
                    ],
                ),
                trigger=Trigger(
                    ui_trigger=UiTrigger(title="Animation", icon="animated_images"),
                    gpio_trigger=GpioTrigger(pin="24"),
                    keyboard_trigger=KeyboardTrigger(keycode="g"),
                ),
            ),
        ],
        description="Capture an animation consisting of one or more still images. It's not a video but a low number of still images.",
    )

    video: list[VideoConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            VideoConfigurationSet(
                name="Video",
                jobcontrol=VideoJobControl(),
                processing=VideoProcessing(),
                trigger=Trigger(ui_trigger=UiTrigger(title="Video", icon="videocam")),
            )
        ),
        default=[
            VideoConfigurationSet(
                jobcontrol=VideoJobControl(),
                processing=VideoProcessing(
                    video_duration=5,
                    boomerang=True,
                    boomerang_speed=2,
                    video_framerate=15,
                ),
                trigger=Trigger(
                    ui_trigger=UiTrigger(title="Boomerang", icon="movie"),
                    gpio_trigger=GpioTrigger(pin="25"),
                    keyboard_trigger=KeyboardTrigger(keycode="v"),
                ),
            ),
        ],
        description="Capture videos from live streaming backend.",
    )

    multicamera: list[MulticameraConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            MulticameraConfigurationSet(
                name="Wigglegram",
                jobcontrol=MulticameraJobControl(),
                processing=MulticameraProcessing(),
                trigger=Trigger(ui_trigger=UiTrigger(title="Wigglegram", icon="3d_rotation")),
            )
        ),
        default=[
            MulticameraConfigurationSet(
                jobcontrol=MulticameraJobControl(),
                processing=MulticameraProcessing(),
                trigger=Trigger(
                    ui_trigger=UiTrigger(title="Wigglegram", icon="3d"),
                    gpio_trigger=GpioTrigger(pin="12"),
                    keyboard_trigger=KeyboardTrigger(keycode="w"),
                ),
            ),
        ],
        description="Capture wigglegrams from a multicamera backend.",
    )
