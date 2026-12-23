"""Set up capture actions: preview drafts, try them with the camera and save a single action.

Drafts are rendered with transient objects only. Neither the gallery nor its cache, statistics or synchronization are involved.
"""

import logging
import shutil
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from glob import glob
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from time import sleep
from typing import IO, Annotated, Any, Generic, NamedTuple, TypeVar

from PIL import Image, ImageFont, ImageOps, UnidentifiedImageError
from pydantic import BaseModel, Field

from .. import DEMOASSETS_PATH, USERDATA_PATH
from ..appconfig import appconfig
from ..database.models import Mediaitem
from ..utils.exceptions import LayoutInvalidError, LayoutRenderBusyError
from ..utils.helper import filenames_sanitize
from ..utils.media_resizer import resize
from .acquisition import AcquisitionService
from .base import BaseService
from .config.action_ids import UnknownActionError
from .config.config_id import ConfigId, new_config_id
from .config.file_suggestions import FONT_SUFFIXES, IMAGE_SUFFIXES
from .config.groups.actions import (
    CollageConfigurationSet,
    CollageProcessing,
    MultiImageJobControl,
    SingleImageConfigurationSet,
    SingleImageJobControl,
    SingleImageProcessing,
)
from .config.models.trigger import UiTrigger
from .configuration import ConfigurationService
from .mediaprocessing.processes import process_and_generate_collage, process_phase1images

logger = logging.getLogger(__name__)

UPLOAD_FOLDER = "uploads"
UPLOAD_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", *FONT_SUFFIXES)  # no svg, it can contain scripts and userdata is public

LayoutConfig = SingleImageProcessing | CollageProcessing

t_JOBCONTROL = TypeVar("t_JOBCONTROL")
t_PROCESSING = TypeVar("t_PROCESSING")


class ImageAsset(NamedTuple):
    image: Image.Image
    transparent_area: tuple[int, int, int, int] | None  # left, top, right, bottom


class ActionButton(BaseModel):
    title: str = Field(default="", description="Label used for the button.")
    icon: str = Field(default="", description="Material icon name for the button.")


class ActionDraft(BaseModel, Generic[t_JOBCONTROL, t_PROCESSING]):
    """An action without ID, that is assigned when saving."""

    name: Annotated[str, Field(min_length=1, description="Name shown when assigning triggers.")]
    processing: t_PROCESSING
    jobcontrol: t_JOBCONTROL | None = Field(
        default=None, description="If omitted, new actions use the defaults and existing actions keep their settings."
    )
    button: ActionButton | None = Field(
        default=None,
        description="Home screen button. If omitted, new actions get a button labeled with the name and existing actions keep their buttons.",
    )


class ImageActionDraft(ActionDraft[SingleImageJobControl, SingleImageProcessing]):
    pass


class CollageActionDraft(ActionDraft[MultiImageJobControl, CollageProcessing]):
    pass


def _validate_assets(value: object) -> None:
    # Walk validated Python values so this covers nested frame, slot, font and watermark paths.
    if isinstance(value, Path):
        # userdata/demoassets is a symlink (junction on Windows) to the packaged assets.
        for base in (Path(USERDATA_PATH), DEMOASSETS_PATH):
            try:
                filenames_sanitize(value.absolute(), base)
                return
            except ValueError:
                continue
        raise LayoutInvalidError("Layout files must be inside userdata.")
    elif isinstance(value, dict):
        for child in value.values():
            _validate_assets(child)
    elif isinstance(value, list):
        for child in value:
            _validate_assets(child)


def _validate_layout(config: LayoutConfig) -> None:
    _validate_assets(config.model_dump(mode="python"))
    for issue in config.save_issues():
        raise LayoutInvalidError(issue.message)
    if isinstance(config, CollageProcessing):
        if Image.MAX_IMAGE_PIXELS and config.canvas_width * config.canvas_height > Image.MAX_IMAGE_PIXELS:
            raise LayoutInvalidError("Canvas too large for preview.")


def _prepare_sample(sample: IO[bytes], folder: Path, index: int) -> Path:
    raw = folder / f"source-{index}.jpg"
    with raw.open("wb") as target:
        shutil.copyfileobj(sample, target)
    with Image.open(raw, formats=["JPEG", "PNG", "WEBP"]) as image:
        if image.format != "JPEG":
            # Use a common intermediate format for non-camera samples.

            converted = folder / f"converted-{index}.jpg"
            ImageOps.exif_transpose(image).convert("RGB").save(converted, quality=98)
            raw = converted
    settings = appconfig.mediaprocessing
    scaled = folder / f"scaled-{index}.jpg"
    resize(raw, scaled, settings.full_still_length, settings.full_resampling_method, settings.full_image_quality)
    return scaled


def _render(config: LayoutConfig, sources: Sequence[IO[bytes]], folder: Path) -> bytes:
    try:
        samples = [_prepare_sample(source, folder, i) for i, source in enumerate(sources)]
    except (UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise LayoutInvalidError("Invalid sample image.") from exc

    # Transient objects only. Neither the gallery service nor its cache is used.
    def process_capture(index: int, settings: SingleImageProcessing) -> Path:
        output = folder / f"capture-{index}.jpg"
        item = Mediaitem(processed=output, pipeline_config=settings.model_dump(mode="json"))
        process_phase1images(samples[index % len(samples)], item)
        return output

    if isinstance(config, SingleImageProcessing):
        return process_capture(0, config).read_bytes()

    slots = [slot for slot in config.merge_definition if not slot.predefined_image]
    inputs = [process_capture(i, config.capture_processing(slot)) for i, slot in enumerate(slots)]
    output = folder / "collage.jpg"
    process_and_generate_collage(inputs, Mediaitem(processed=output, pipeline_config=config.model_dump(mode="json")))
    return output.read_bytes()


class ActionEditorService(BaseService):
    def __init__(self, acquisition_service: AcquisitionService, config_service: ConfigurationService):
        super().__init__()

        self._acquisition_service = acquisition_service
        self._config_service = config_service
        self._render_lock = Lock()

    def start(self):
        super().start()
        super().started()

    def stop(self):
        super().stop()
        super().stopped()

    @contextmanager
    def _render_folder(self) -> Generator[Path]:
        if not self._render_lock.acquire(blocking=False):
            raise LayoutRenderBusyError("Another layout is rendering.")
        try:
            with TemporaryDirectory(prefix="photobooth-layout-") as directory:
                yield Path(directory)
        finally:
            self._render_lock.release()

    def preview(self, config: LayoutConfig, samples: Sequence[IO[bytes]]) -> bytes:
        """Render the draft with sample images. Samples are reused if there are more captures than samples."""
        _validate_layout(config)
        count = sum(slot.predefined_image is None for slot in config.merge_definition) if isinstance(config, CollageProcessing) else 1
        if not samples or len(samples) > count:
            raise LayoutInvalidError("Unexpected number of samples.")

        with self._render_folder() as folder:
            return _render(config, samples, folder)

    def test_shoot(self, config: LayoutConfig, countdown: float = 0) -> bytes:
        """Render the draft with one photo taken now by the stills camera. Collages use it for every capture. The photo is discarded."""
        _validate_layout(config)

        with self._render_folder() as folder:
            self._acquisition_service.thrill_still()
            sleep(countdown)
            captured = self._acquisition_service.wait_for_still_file()

            # moved, so it is removed along with the folder
            photo = Path(shutil.move(captured, folder / f"photo{captured.suffix}"))
            with photo.open("rb") as source:
                return _render(config, [source], folder)

    def create_action(self, draft: ImageActionDraft | CollageActionDraft) -> ConfigId:
        _validate_layout(draft.processing)

        button = draft.button.model_dump(exclude_unset=True) if draft.button else {}

        with self._config_service.edit("app") as config:
            action_id = new_config_id(appconfig.action_registry())
            if isinstance(draft, ImageActionDraft):
                kind, icon = "image", "photo_camera"
                action = SingleImageConfigurationSet(
                    id=action_id, name=draft.name, jobcontrol=draft.jobcontrol or SingleImageJobControl(), processing=draft.processing
                )
            else:
                kind, icon = "collage", "auto_awesome_mosaic"
                action = CollageConfigurationSet(
                    id=action_id, name=draft.name, jobcontrol=draft.jobcontrol or MultiImageJobControl(), processing=draft.processing
                )
            config["actions"][kind].append(action.model_dump(mode="json"))
            row = UiTrigger(action_id=action_id, **{"title": draft.name, "icon": icon, **button})
            config["triggers"]["buttons"].append(row.model_dump(mode="json"))

        logger.info(f"created {kind} action {action_id}")
        return action_id

    def update_action(self, action_id: ConfigId, draft: ImageActionDraft | CollageActionDraft) -> None:
        _validate_layout(draft.processing)
        kind = "image" if isinstance(draft, ImageActionDraft) else "collage"

        with self._config_service.edit("app") as config:
            if appconfig.resolve_action(action_id)[0] != kind:
                raise UnknownActionError(action_id)
            action = next(row for row in config["actions"][kind] if row["id"] == action_id)
            action.update(draft.model_dump(mode="json", include={"name", "processing"}))
            if draft.jobcontrol:
                action["jobcontrol"] = draft.jobcontrol.model_dump(mode="json")
            if draft.button:
                self._set_button(config, action_id, draft.button)

        logger.info(f"updated {kind} action {action_id}")

    @staticmethod
    def _set_button(config: dict[str, Any], action_id: ConfigId, button: ActionButton) -> None:
        changes = button.model_dump(exclude_unset=True)
        for row in config["triggers"]["buttons"]:
            if row["action_id"] == action_id:
                row.update(changes)  # keep color and enabled state
                return
        config["triggers"]["buttons"].append(UiTrigger(action_id=action_id, **changes).model_dump(mode="json"))

    @staticmethod
    def list_assets() -> list[Path]:
        """Images and fonts that can be used in layouts."""
        files = (Path(path) for path in glob(f"{Path(USERDATA_PATH)}/**/*", recursive=True))  # follows the demoassets link
        return sorted(path for path in files if path.suffix.lower() in IMAGE_SUFFIXES + FONT_SUFFIXES and path.is_file())

    @staticmethod
    def inspect_image(file: Path) -> ImageAsset:
        """Details to position photos and texts. The transparent area is where a frame shows the photo."""
        _validate_assets(file)
        try:
            with Image.open(file) as source:
                image = source.convert("RGBA")
        except (FileNotFoundError, UnidentifiedImageError, Image.DecompressionBombError) as exc:
            raise LayoutInvalidError("The file is no readable image.") from exc
        area = image.getchannel("A").point(lambda alpha: 255 if alpha < 255 else 0).getbbox()  # same as ImageFrameStep
        return ImageAsset(image, area)

    @staticmethod
    def add_asset(filename: str, data: bytes) -> Path:
        """Store an image or font in userdata. Existing files are never replaced, because actions might use them."""
        file = Path(USERDATA_PATH, UPLOAD_FOLDER, filename)
        if Path(filename).name != filename or file.suffix.lower() not in UPLOAD_SUFFIXES:
            raise LayoutInvalidError(f"Provide a filename without folder and one of the types {', '.join(UPLOAD_SUFFIXES)}.")
        try:
            if file.suffix.lower() in FONT_SUFFIXES:
                ImageFont.truetype(BytesIO(data))
            else:
                with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
                    image.load()
        except (OSError, Image.DecompressionBombError) as exc:
            raise LayoutInvalidError("The file is no readable image or font.") from exc

        file.parent.mkdir(parents=True, exist_ok=True)
        try:
            with file.open("xb") as target:
                target.write(data)
        except FileExistsError as exc:
            raise LayoutInvalidError(f"{file} already exists. Choose another filename.") from exc
        logger.info(f"added asset {file}")
        return file
