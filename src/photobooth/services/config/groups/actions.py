from collections.abc import Iterator
from pathlib import Path
from typing import Generic, TypeVar

from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, PositiveInt
from pydantic_extra_types.color import Color

from .. import action_ids, messages
from ..baseconfig import SaveIssue, new_item_default
from ..enabled_if import enabled_if
from ..file_suggestions import OptionalImageFile
from ..models.frameoverlay import FrameOverlay
from ..models.models import (
    AnimationMergeDefinition,
    CanvasElement,
    CollageMergeDefinition,
    ImageElementConfig,
    ImageFilter,
    PluginFilters,
    TextElementConfig,
)
from ..models.watermark import Watermark
from ..serializer import HexColor


class SingleImageJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for single captures")

    countdown_capture: float = Field(
        title="Countdown",
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds when the user starts a capture.",
    )


class MultiImageJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(
        title="Job control for multiple captures", json_schema_extra=enabled_if(ask_approval_each_capture=("approve_autoconfirm_timeout",))
    )

    countdown_capture: float = Field(
        title="Countdown",
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds when the user starts a capture.",
    )
    countdown_capture_second_following: float = Field(
        title="Countdown (Following Captures)",
        default=1.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds for the second and following captures of a collage.",
    )

    ask_approval_each_capture: bool = Field(
        default=False,
        description="Stop after each capture and ask whether to continue or retake it. If disabled, every capture is approved automatically.",
    )
    approve_autoconfirm_timeout: NonNegativeFloat = Field(
        default=15.0,
        description="If users have to approve captures, the job continues after this time without a response and the capture counts as approved.",
    )

    show_individual_captures_in_gallery: bool = Field(
        default=False,
        description="Show individual captures in the gallery. Hidden captures are still stored in the data folder. (Note: changing this setting does not change the visibility of already captured images.)",
    )


class VideoJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for video captures")

    countdown_capture: float = Field(
        title="Countdown",
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds when the user starts a capture.",
    )


class MulticameraJobControl(BaseModel):
    """Configure job control affecting the procedure."""

    model_config = ConfigDict(title="Job control for wigglegram-multicamera captures")

    countdown_capture: float = Field(
        title="Countdown",
        default=2.0,
        multiple_of=0.1,
        ge=0,
        le=20,
        description="Countdown in seconds when the user starts a capture.",
    )

    show_individual_captures_in_gallery: bool = Field(
        default=False,
        description="Show individual captures in the gallery. Hidden captures are still stored in the data folder. (Note: changing this setting does not change the visibility of already captured images.)",
    )


def _element_issues(field: str, elements: list[CanvasElement]) -> Iterator[SaveIssue]:
    for index, element in enumerate(elements):
        if isinstance(element, ImageElementConfig):
            if not element.image:
                yield SaveIssue((field, index, "image"), messages.ELEMENT_IMAGE_MISSING, ((field + "_enable",),))
        elif element.text and not element.font:
            yield SaveIssue((field, index, "font"), messages.ELEMENT_FONT_MISSING, ((field + "_enable",), (field, index, "text")))


def _watermark_issues(watermark: Watermark) -> Iterator[SaveIssue]:
    if watermark.enable and not watermark.image:
        yield SaveIssue(("watermark", "image"), messages.WATERMARK_IMAGE_MISSING, (("watermark", "enable"),))


class SingleImageProcessing(BaseModel):
    """Configure stages how to process images after capture."""

    model_config = ConfigDict(
        title="Single captures processing after capture",
        json_schema_extra=enabled_if(
            fill_background_enable=("fill_background_color",), img_background_enable=("img_background_file",), elements_enable=("elements",)
        ),
    )

    remove_background: bool = Field(
        json_schema_extra={"computeIntense": True},
        default=False,
        description="Use AI to remove the background from the captured image. Results may vary. There are different models available in the mediaprocessing section.",
    )

    fill_background_enable: bool = Field(
        title="Use Background Color",
        default=False,
        description="Apply a solid color background to the captured photo (only useful if the image is extended or its background removed).",
    )
    fill_background_color: HexColor = Field(
        title="Background Color",
        default=Color("#2D68C4"),
        description="Solid color used to fill background.",
    )
    img_background_enable: bool = Field(
        title="Use Background Image",
        default=False,
        description="Add an image from a file to the background (only useful if the image is extended or its background removed).",
    )
    img_background_file: OptionalImageFile = Field(
        title="Background Image",
        default=None,
        description="Image file to use as background filling transparent area. The file must be in the userdata folder of the working directory.",
    )

    image_filter: ImageFilter = Field(default=PluginFilters("original"))

    img_frame: FrameOverlay = Field(
        default=FrameOverlay(
            enable=False,
            image=None,
            mirror_effect=False,
        ),
    )

    elements_enable: bool = Field(
        title="Enable Texts and Images",
        default=False,
        description="Apply the texts and images below.",
    )
    elements: list[CanvasElement] = Field(
        default=[],
        description="Texts and images (like logos or watermarks) to overlay on images after capture. Elements are drawn in list order, later elements on top. Pos X/Pos Y is the element's top-left corner in pixels, measured from the top-left corner (0/0) of the image. Rotation is around the element's center. Files must be in the userdata folder of the working directory.",
    )
    watermark: Watermark = Field(default=Watermark())

    def save_issues(self) -> Iterator[SaveIssue]:
        if self.img_background_enable and not self.img_background_file:
            yield SaveIssue(("img_background_file",), messages.BACKGROUND_IMAGE_MISSING, (("img_background_enable",),))
        if self.img_frame.enable and not self.img_frame.image:
            yield SaveIssue(("img_frame", "image"), messages.FRAME_IMAGE_MISSING, (("img_frame", "enable"),))
        if self.elements_enable:
            yield from _element_issues("elements", self.elements)
        yield from _watermark_issues(self.watermark)


def _capture_issues(processing: "CollageProcessing | AnimationProcessing") -> Iterator[SaveIssue]:
    if not any(slot.predefined_image is None for slot in processing.merge_definition):
        yield SaveIssue(("merge_definition",), messages.CAPTURE_MISSING)


class CollageProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(
        title="Collage processing",
        json_schema_extra=enabled_if(
            capture_fill_background_enable=("capture_fill_background_color",),
            capture_img_background_enable=("capture_img_background_file",),
            canvas_fill_background_enable=("canvas_fill_background_color",),
            canvas_img_background_enable=("canvas_img_background_file",),
            canvas_img_front_enable=("canvas_img_front_file",),
            canvas_elements_enable=("canvas_elements",),
        ),
    )

    ## phase 1 per capture application on collage also. settings taken from PipelineImage if needed

    capture_remove_background: bool = Field(
        title="Remove Background",
        json_schema_extra={"computeIntense": True},
        default=False,
        description="Use AI to remove the background from the captured image. Results may vary. There are different models available in the mediaprocessing section.",
    )

    capture_fill_background_enable: bool = Field(
        title="Use Photo Background Color",
        default=False,
        description="Apply a solid color background to the captured photo (only useful if the image is extended or its background removed).",
    )
    capture_fill_background_color: HexColor = Field(
        title="Photo Background Color",
        default=Color("#2D68C4"),
        description="Solid color used to fill background.",
    )
    capture_img_background_enable: bool = Field(
        title="Use Photo Background Image",
        default=False,
        description="Add an image from a file to the background (only useful if the image is extended or its background removed).",
    )
    capture_img_background_file: OptionalImageFile = Field(
        title="Photo Background Image",
        default=None,
        description="Image file to use as background filling transparent area. The file must be in the userdata folder of the working directory.",
    )

    ## phase 2 per collage settings.

    canvas_width: PositiveInt = Field(
        default=1920,
        description="Width (X) of the resulting collage in pixels. Higher values give better quality but take longer to process. The aspect ratio is always kept.",
    )
    canvas_height: PositiveInt = Field(
        default=1280,
        description="Height (Y) of the resulting collage in pixels. Higher values give better quality but take longer to process. The aspect ratio is always kept.",
    )
    merge_definition: list[CollageMergeDefinition] = Field(
        description="How to arrange the single images in the collage. Pos X/Pos Y are measured in pixels from the top-left corner (0/0) of the image, Width/Height are in pixels. The aspect ratio is always kept. Predefined image files are used instead of a camera capture. The file must be in the userdata folder of the working directory.",
    )
    canvas_fill_background_enable: bool = Field(
        title="Use Background Color",
        default=False,
        description="Apply a solid color background to the collage.",
    )
    canvas_fill_background_color: HexColor = Field(
        title="Background Color",
        default=Color("#2e6f40"),
        description="Solid color used to fill background.",
    )
    canvas_img_background_enable: bool = Field(
        title="Use Background Image",
        default=False,
        description="Add image from file to background.",
    )
    canvas_img_background_file: OptionalImageFile = Field(
        title="Background Image",
        default=None,
        description="Image file to use as background filling transparent area. The file must be in the userdata folder of the working directory.",
    )
    canvas_img_front_enable: bool = Field(
        title="Use Foreground Image",
        default=False,
        description="Overlay an image on top of the collage.",
    )
    canvas_img_front_file: OptionalImageFile = Field(
        title="Foreground Image",
        default=None,
        description="Image placed on top of photos and backgrounds. Photos only show through transparent areas, so use a PNG. The file must be in the userdata folder of the working directory.",
    )
    canvas_elements_enable: bool = Field(
        title="Enable Texts and Images",
        default=False,
        description="Apply the texts and images below.",
    )
    canvas_elements: list[CanvasElement] = Field(
        default=[],
        description="Texts and images (like logos or watermarks) to overlay on the final collage. Elements are drawn in list order, later elements on top. Pos X/Pos Y is the element's top-left corner in pixels, measured from the top-left corner (0/0) of the image. Rotation is around the element's center. Files must be in the userdata folder of the working directory.",
    )
    watermark: Watermark = Field(default=Watermark())

    @classmethod
    def new_collage(cls) -> "CollageProcessing":
        collage = cls(merge_definition=[])
        collage.merge_definition.append(CollageMergeDefinition(pos_x=0, pos_y=0, width=collage.canvas_width, height=collage.canvas_height))
        return collage

    def capture_processing(self, slot: CollageMergeDefinition) -> SingleImageProcessing:
        """Phase one settings shared by camera jobs and editor renders."""
        return SingleImageProcessing(
            remove_background=self.capture_remove_background,
            fill_background_enable=self.capture_fill_background_enable,
            fill_background_color=self.capture_fill_background_color,
            img_background_enable=self.capture_img_background_enable,
            img_background_file=self.capture_img_background_file,
            image_filter=slot.image_filter,
            elements_enable=False,
            img_frame=FrameOverlay(enable=False),
        )

    def save_issues(self) -> Iterator[SaveIssue]:
        yield from _capture_issues(self)
        if self.capture_img_background_enable and not self.capture_img_background_file:
            yield SaveIssue(
                ("capture_img_background_file",),
                messages.CAPTURE_BACKGROUND_IMAGE_MISSING,
                (("capture_img_background_enable",),),
            )
        if self.canvas_img_background_enable and not self.canvas_img_background_file:
            yield SaveIssue(("canvas_img_background_file",), messages.CANVAS_BACKGROUND_IMAGE_MISSING, (("canvas_img_background_enable",),))
        if self.canvas_img_front_enable and not self.canvas_img_front_file:
            yield SaveIssue(("canvas_img_front_file",), messages.CANVAS_FOREGROUND_IMAGE_MISSING, (("canvas_img_front_enable",),))
        if self.canvas_elements_enable:
            yield from _element_issues("canvas_elements", self.canvas_elements)
        yield from _watermark_issues(self.watermark)


class AnimationProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Animation processing after capture")

    ## phase 2 per collage settings.

    canvas_width: PositiveInt = Field(
        default=1500,
        description="Width (X) of the resulting animated image in pixels. Higher values give better quality but take longer to process. The aspect ratio is always kept.",
    )
    canvas_height: PositiveInt = Field(
        default=900,
        description="Height (Y) of the resulting animated image in pixels. Higher values give better quality but take longer to process. The aspect ratio is always kept.",
    )
    merge_definition: list[AnimationMergeDefinition] = Field(
        default=[],
        description="Sequence captures and predefined images to line up in the resulting animated image. Predefined images are used instead of a camera capture. The file must be in the userdata folder of the working directory.",
    )

    def save_issues(self) -> Iterator[SaveIssue]:
        yield from _capture_issues(self)


class VideoProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Video Processing", json_schema_extra=enabled_if(boomerang=("boomerang_speed",)))

    video_duration: PositiveInt = Field(
        default=5,
        description="Maximum duration of the video. Users can stop earlier, otherwise recording stops automatically after this time.",
    )
    boomerang: bool = Field(
        default=False,
        description="Create boomerang videos: the video automatically plays forward and then in reverse.",
    )
    boomerang_speed: float = Field(
        default=1,
        ge=0.5,
        le=2,
        description="Speed up the resulting boomerang. 1 is normal speed, 2 is double.",
    )
    video_framerate: int = Field(
        title="Video Frame Rate",
        default=25,
        ge=1,
        le=30,
        description="Video frame rate (frames per second).",
    )
    record_audio: bool = Field(
        default=False,
        description="Record audio with the default microphone of the system. Boomerang videos have no audio.",
    )


class MulticameraProcessing(BaseModel):
    """Configure stages how to process collage after capture."""

    model_config = ConfigDict(title="Wigglegram-multicamera processing")

    duration: int = Field(
        default=125,
        ge=100,
        le=500,
        description="Duration of each frame in milliseconds. Wigglegrams usually look good with 100-200ms per frame.",
    )
    image_filter: ImageFilter = Field(
        default=PluginFilters("original"),
    )


t_JOBCONTROL = TypeVar("t_JOBCONTROL")
t_PROCESSING = TypeVar("t_PROCESSING")


class BaseConfigurationSet(BaseModel, Generic[t_JOBCONTROL, t_PROCESSING]):
    name: str = Field(
        default="default action",
        description="Name shown when assigning triggers. Renaming keeps existing bindings.",
    )

    jobcontrol: t_JOBCONTROL
    processing: t_PROCESSING
    id: action_ids.ActionId = Field(title="ID")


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
                id=action_ids.IMAGE,
            ),
            exclude={"id"},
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
                name="Image",
                id=action_ids.IMAGE,
            ),
        ],
        description="Capture single photos.",
    )

    collage: list[CollageConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            CollageConfigurationSet(
                name="Collage",
                jobcontrol=MultiImageJobControl(),
                processing=CollageProcessing.new_collage(),
                id=action_ids.COLLAGE,
            ),
            exclude={"id"},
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
                name="Collage",
                id=action_ids.COLLAGE,
            )
        ],
        description="Capture collages made of one or more still images.",
    )

    animation: list[AnimationConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            AnimationConfigurationSet(
                name="Animation",
                jobcontrol=MultiImageJobControl(),
                processing=AnimationProcessing(merge_definition=[AnimationMergeDefinition(), AnimationMergeDefinition()]),
                id=action_ids.ANIMATION,
            ),
            exclude={"id"},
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
                name="Animation",
                id=action_ids.ANIMATION,
            ),
        ],
        description="Capture an animation made of a few still images (not a video).",
    )

    video: list[VideoConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            VideoConfigurationSet(
                name="Video",
                jobcontrol=VideoJobControl(),
                processing=VideoProcessing(),
                id=action_ids.VIDEO,
            ),
            exclude={"id"},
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
                name="Boomerang",
                id=action_ids.VIDEO,
            ),
        ],
        description="Capture videos with the live preview camera.",
    )

    multicamera: list[MulticameraConfigurationSet] = Field(
        json_schema_extra=new_item_default(
            MulticameraConfigurationSet(
                name="Wigglegram",
                jobcontrol=MulticameraJobControl(),
                processing=MulticameraProcessing(),
                id=action_ids.MULTICAMERA,
            ),
            exclude={"id"},
        ),
        default=[
            MulticameraConfigurationSet(
                jobcontrol=MulticameraJobControl(),
                processing=MulticameraProcessing(),
                name="Wigglegram",
                id=action_ids.MULTICAMERA,
            ),
        ],
        description="Capture wigglegrams with a multicamera backend.",
    )
