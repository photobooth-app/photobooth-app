"""Render an unsaved action with editor samples, outside the capture and gallery lifecycle."""

import logging
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from threading import Lock
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError
from pydantic import ValidationError

from ... import DEMOASSETS_PATH, USERDATA_PATH
from ...appconfig import appconfig
from ...database.models import Mediaitem
from ...services.config.groups.actions import CollageProcessing, SingleImageProcessing
from ...services.mediaprocessing.processes import process_and_generate_collage, process_phase1images
from ...utils.helper import filenames_sanitize
from ...utils.media_resizer import resize

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/layout-preview", tags=["admin"])
_render_lock = Lock()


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
        raise HTTPException(422, "Layout files must be inside userdata.")
    elif isinstance(value, dict):
        for child in value.values():
            _validate_assets(child)
    elif isinstance(value, list):
        for child in value:
            _validate_assets(child)


def _prepare_sample(upload: UploadFile, folder: Path, index: int) -> Path:
    raw = folder / f"source-{index}.jpg"
    with raw.open("wb") as target:
        copyfileobj(upload.file, target)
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


def _render(config: SingleImageProcessing | CollageProcessing, uploads: list[UploadFile], folder: Path) -> bytes:
    samples = [_prepare_sample(upload, folder, i) for i, upload in enumerate(uploads)]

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


@router.post("/{kind}", response_class=Response, responses={200: {"content": {"image/jpeg": {}}}})
def render_layout(
    kind: Literal["image", "collage"],
    draft: Annotated[str, Form()],
    samples: Annotated[list[UploadFile], File()],
):
    try:
        config = (SingleImageProcessing if kind == "image" else CollageProcessing).model_validate_json(draft)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid layout or missing asset.") from exc
    _validate_assets(config.model_dump(mode="python"))
    for issue in config.save_issues():
        raise HTTPException(422, issue.message)

    if isinstance(config, CollageProcessing):
        if Image.MAX_IMAGE_PIXELS and config.canvas_width * config.canvas_height > Image.MAX_IMAGE_PIXELS:
            raise HTTPException(422, "Canvas too large for preview.")
        count = sum(slot.predefined_image is None for slot in config.merge_definition)
    else:
        count = 1
    if not samples or len(samples) > count:
        raise HTTPException(422, "Unexpected number of samples.")

    if not _render_lock.acquire(blocking=False):
        raise HTTPException(429, "Another layout is rendering.")
    try:
        with TemporaryDirectory(prefix="photobooth-layout-") as directory:
            result = _render(config, samples, Path(directory))
        return Response(result, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except (UnidentifiedImageError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "Invalid sample image.") from exc
    except Exception as exc:
        logger.exception("Could not render layout")
        raise HTTPException(500, "Could not render layout.") from exc
    finally:
        _render_lock.release()
