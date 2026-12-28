from __future__ import annotations

import hashlib
import logging
import math
from collections import OrderedDict
from collections.abc import Sequence
from datetime import datetime
from enum import Enum
from itertools import chain
from pathlib import Path
from threading import Lock
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic_extra_types.color import Color

from ....plugins import pm
from ....utils.exceptions import PipelineError
from ....utils.metrics_timer import MetricsTimer
from ....utils.rembg.rembg import remove
from ....utils.rembg.session_factory import new_session
from ....utils.rembg.sessions.base import BaseSession
from ...config.groups.mediaprocessing import RembgModelType
from ...config.models import models
from ..context import ImageContext
from ..pipeline import NextStep, PipelineStep

logger = logging.getLogger(__name__)

rembg_session: BaseSession | None = None
REMOVE_CACHE: OrderedDict[str, Image.Image] = OrderedDict()
MAX_CACHE = 3
LOCK_CACHE = Lock()


def get_plugin_avail_filters():
    return (("original", "original"),) + tuple(((f, f"{f}")) for f in chain(*pm.hook.mp_avail_filter()))


def get_plugin_userselectable_filters():
    return (("original", "original"),) + tuple(((f, f"{f}")) for f in chain(*pm.hook.mp_userselectable_filter()))


# AI styles can be added, removed or disabled while the app is running.
# Only the fixed filters belong in the enum created at import time.
AI_FILTER_PREFIX = "FilterAiRestyler."
PluginFilters = Enum("PluginFilters", [(key, value) for key, value in get_plugin_avail_filters() if not key.startswith(AI_FILTER_PREFIX)], type=str)


def is_filter_available(filter_id: str) -> bool:
    return any(key == filter_id for key, _ in get_plugin_avail_filters())


class PluginFilterStep(PipelineStep):
    def __init__(self, plugin_filter: models.ImageFilter) -> None:
        self.plugin_filter = plugin_filter.value if isinstance(plugin_filter, PluginFilters) else plugin_filter

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        if not self.plugin_filter or self.plugin_filter == "original":
            next_step(context)
            return

        if self.plugin_filter.startswith(AI_FILTER_PREFIX) and not is_filter_available(self.plugin_filter):
            logger.warning("AI filter %s is unavailable, continuing without it", self.plugin_filter)
            next_step(context)
            return

        try:
            manipulated_image = pm.hook.mp_filter_pipeline_step(
                image=context.image.copy(),
                plugin_filter=self.plugin_filter,
                preview=context.preview,
            )
        except Exception as exc:
            raise PipelineError(f"plugin filter error: {exc}") from exc

        assert isinstance(manipulated_image, Image.Image), "plugin filter result is wrong type!"

        context.image = manipulated_image

        next_step(context)


class FillBackgroundStep(PipelineStep):
    def __init__(self, color: Color | str) -> None:
        self.color = color

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        if not context.image.has_transparency_data:
            logger.warning("no transparency in image, fill background skipped!")
            next_step(context)
            return  # needed, otherwise remaining code will be executed after returning from next_step

        # force color to be of type color again, might be bug in pydantic.
        bg_filled_img = Image.new(mode=context.image.mode, size=context.image.size, color=Color(self.color).as_rgb_tuple())
        bg_filled_img.paste(context.image, mask=context.image)

        context.image = bg_filled_img
        del bg_filled_img

        next_step(context)


class ImageMountStep(PipelineStep):
    def __init__(self, background_file: Path | str, reverse: bool = False) -> None:
        self.background_file = background_file
        self.reverse = reverse

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        if not context.image.has_transparency_data:
            logger.warning("no transparency in image, fill background skipped!")
            next_step(context)
            return  # needed, otherwise remaining code will be executed after returning from next_step

        try:
            background_path = self.background_file
            background_img = Image.open(background_path).convert("RGBA")
        except FileNotFoundError as exc:
            raise PipelineError(f"file {str(self.background_file)} not found!") from exc

        # fit background image to actual image size
        # this might crop the background but fills the image fully. automatic centered.
        background_img_adjusted = ImageOps.fit(background_img, context.image.size, method=context.resampling)

        # paste the actual image to the background
        if self.reverse:
            # copy() to output a new image so return output is consistent between reverse True/False
            output = context.image.copy()
            # mount loaded file on top of image.
            output.paste(background_img_adjusted, mask=background_img_adjusted)
            context.image = output
        else:
            # mount image on top of loaded file.
            background_img_adjusted.paste(context.image, mask=context.image)
            context.image = background_img_adjusted

        next_step(context)


class ImageFrameStep(PipelineStep):
    """optimized function for use on single images.
    resulting size is derived from the frame, since frame is considered as the "master"
    detects transparent area in frame and fits captured image best as possible
    using fit-cover strategy. means captured image can loose some parts if
    aspect ratio of transparent area and captured image are not equal"""

    def __init__(self, frame_file: Path | str) -> None:
        self.frame_file = frame_file

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        # check frame is avail, otherwise send pipelineerror

        try:
            frame_path = self.frame_file
            # convert to rgba because there could be paletted PNGs in mode P but still with alpha in info.transparency.
            # converting to RGBA moves info.transparency to actual channel and handling is easy
            image_frame = Image.open(frame_path).convert("RGBA")
        except FileNotFoundError as exc:
            raise PipelineError(f"file {str(self.frame_file)} not found!") from exc

        try:
            # detect boundary box of transparent area, for this get alphachannel, invert and getbbox:
            alpha = image_frame.getchannel("A")
            mask_np = (np.asarray(alpha) < 255).astype(np.uint8) * 255  # Maske erzeugen: 255 für transparent, 0 für opaque
            mask = Image.fromarray(mask_np, mode="L")

            transparent_xy = mask.getbbox()

        except Exception as exc:  # no transparent channel A
            raise PipelineError(f"error processing image, cannot apply stage, error {exc}") from exc

        if transparent_xy is None:
            raise PipelineError("image has alphachannel but actually has not transparent area, cannot apply stage")

        transparent_size = (transparent_xy[2] - transparent_xy[0], transparent_xy[3] - transparent_xy[1])

        logger.info(f"detected transparent area {transparent_xy=}, {transparent_size=}")

        # create a fitted version of input image (captured) that will cover-fit the transparent area
        image_fitted = ImageOps.fit(context.image, transparent_size, method=context.resampling)

        # create new image
        result_image = Image.new("RGBA", image_frame.size)  # with alpha channel of same size as frame image
        result_image.paste(image_fitted, box=transparent_xy)  # first paste fitted image to result
        result_image.paste(image_frame, mask=image_frame)  # second paste frame with transparency mask on top

        context.image = result_image
        del image_fitted
        del image_frame

        next_step(context)


class CanvasElementsStep(PipelineStep):
    """Draw texts and images onto the image. Elements are drawn in list order, so later elements are on top.
    Position is the element's top-left corner, rotation is around the element's center."""

    def __init__(self, elements: Sequence[models.CanvasElement]) -> None:
        self.elements = elements

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        updated_image = context.image.copy()

        for element in self.elements:
            if isinstance(element, models.ImageElementConfig):
                updated_image = self.apply_image(updated_image, element, context.resampling)
            else:
                self.apply_text(updated_image, element)

        context.image = updated_image
        del updated_image

        next_step(context)

    @staticmethod
    def apply_text(image: Image.Image, textconfig: models.TextElementConfig) -> None:
        logger.debug(f"apply text: {textconfig.text}")

        if not textconfig.text:
            # skip this one because empty.
            return

        # check font is avail, otherwise send pipelineerror
        if not textconfig.font:
            raise PipelineError("text to apply to image but no font defined!")

        if not textconfig.font.is_file():
            raise PipelineError(f"font {textconfig.font} not found!")

        img_font = ImageFont.truetype(font=str(textconfig.font), size=textconfig.font_size)

        draw_rotated_text(
            image=image,
            angle=textconfig.rotate,
            xy=(textconfig.pos_x, textconfig.pos_y),
            text=textconfig.text.format(
                date=datetime.now().strftime("%x"),
                time=datetime.now().strftime("%X"),
            ),
            fill=Color(textconfig.color).as_rgb_tuple(),
            font=img_font,
        )

    @staticmethod
    def apply_image(image: Image.Image, imageconfig: models.ImageElementConfig, resampling: Image.Resampling) -> Image.Image:
        logger.debug(f"apply image: {imageconfig.image}")

        if not imageconfig.image:
            raise PipelineError("image element to apply but no image defined!")

        try:
            element_img = Image.open(imageconfig.image).convert("RGBA")
        except FileNotFoundError as exc:
            raise PipelineError(f"file {imageconfig.image} not found!") from exc

        box = (imageconfig.width, imageconfig.height)
        fitted = ImageOps.contain(element_img, box, method=resampling)
        layer = Image.new("RGBA", box, (0, 0, 0, 0))
        layer.paste(fitted, ((box[0] - fitted.width) // 2, (box[1] - fitted.height) // 2))

        if imageconfig.opacity < 1.0:
            layer.putalpha(layer.getchannel("A").point(lambda a: round(a * imageconfig.opacity)))

        if imageconfig.rotate != 0:
            # expand keeps the rotated layer's center at the layer center, so it can be aligned to the element center below
            layer = layer.rotate(imageconfig.rotate, expand=True, resample=Image.Resampling.BICUBIC)

        center = (imageconfig.pos_x + box[0] / 2, imageconfig.pos_y + box[1] / 2)
        offset = (round(center[0] - layer.width / 2), round(center[1] - layer.height / 2))

        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        overlay.paste(layer, offset)
        composed = Image.alpha_composite(image.convert("RGBA"), overlay)

        return composed if image.mode == "RGBA" else composed.convert(image.mode)


class WatermarkStep(PipelineStep):
    def __init__(self, image: Path | str, fill_method: Literal["cover", "contain"]) -> None:
        self.image = image
        self.fill_method = fill_method

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        try:
            with Image.open(self.image) as image:
                watermark = image.convert("RGBA")
        except FileNotFoundError as exc:
            raise PipelineError(f"file {self.image} not found!") from exc

        if self.fill_method == "cover":
            watermark = ImageOps.fit(watermark, context.image.size, method=context.resampling)
        elif self.fill_method == "contain":
            fitted = ImageOps.contain(watermark, context.image.size, method=context.resampling)
            # catch 1px width/height only watermarks (extreme cases, but watermarks might be strange ;)
            if not fitted.width or not fitted.height:
                fitted = watermark.resize((max(1, fitted.width), max(1, fitted.height)), context.resampling)
            watermark = fitted
        else:
            raise ValueError(f"unsupported watermark fill method: {self.fill_method}")

        result = context.image.convert("RGBA")
        result.alpha_composite(watermark, dest=((result.width - watermark.width) // 2, (result.height - watermark.height) // 2))
        context.image = result.convert("RGB") if context.image.mode == "RGB" else result

        next_step(context)


class RemovebgStep(PipelineStep):
    def __init__(self, model_name: RembgModelType) -> None:
        self.model_name = model_name

    @staticmethod
    def hash_image_fast(img: Image.Image):
        h = hashlib.sha256()
        h.update(img.mode.encode())
        h.update(str(img.size).encode())
        h.update(img.tobytes())
        return h.hexdigest()

    def remove_with_cache(self, img: Image.Image, session: BaseSession | None = None) -> Image.Image:
        global rembg_session

        key = f"{self.model_name}:{self.hash_image_fast(img)}"

        with LOCK_CACHE:
            if key in REMOVE_CACHE:
                REMOVE_CACHE.move_to_end(key)
                return REMOVE_CACHE[key].copy()

            if session is None:
                # maybe in future we can reuse a session and predownload models, but as of now we start a session only on first use
                if not rembg_session or rembg_session.name() != self.model_name:
                    logger.debug(f"ai background removal model {self.model_name} session initialized")
                    rembg_session = new_session(model_name=self.model_name)
                session = rembg_session

            with MetricsTimer(f"background removal using AI model '{self.model_name}'"):
                result = remove(img=img, session=session)

            assert type(result) is Image.Image

            REMOVE_CACHE[key] = result
            REMOVE_CACHE.move_to_end(key)

            if len(REMOVE_CACHE) > MAX_CACHE:
                REMOVE_CACHE.popitem(last=False)

            return result.copy()

    def __call__(self, context: ImageContext, next_step: NextStep) -> None:
        try:
            cutout_image = self.remove_with_cache(img=context.image)

            assert type(cutout_image) is Image.Image
            assert cutout_image is not context.image

            context.image = cutout_image
            del cutout_image  # only if assert abotve is correct.

        except Exception as exc:
            logger.error(f"could not remove background, error {exc}")
            # log the err, but continue anyways...

        next_step(context)


def draw_rotated_text(image: Image.Image, angle: int, xy: tuple[int, int], text: str, fill, font: ImageFont.FreeTypeFont):
    """Draw text at an angle into an image.

    Only the part of the image the text covers is worked on, rotating a mask of the whole image takes long.

    :param image: Image to write text into
    :param angle: Angle to write text at, counter clockwise around the text's center
    """
    x0, y0, x1, y1 = ImageDraw.Draw(Image.new("L", (1, 1))).textbbox(xy, text, font=font)
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2

    # whatever the angle, the text stays within the circle around its center
    reach = math.hypot(x1 - x0, y1 - y0) / 2 if angle else 0
    left, top = max(0, math.floor(min(x0, cx - reach)) - 4), max(0, math.floor(min(y0, cy - reach)) - 4)
    right, bottom = min(image.width, math.ceil(max(x1, cx + reach)) + 4), min(image.height, math.ceil(max(y1, cy + reach)) + 4)
    if right <= left or bottom <= top:
        return  # the text is outside of the image

    # the transparency mask of the text, "L" = 8bit pixels, greyscale
    mask = Image.new("L", (right - left, bottom - top), 0)
    ImageDraw.Draw(mask).text((xy[0] - left, xy[1] - top), text, 255, font=font)

    if angle:
        mask = mask.rotate(angle, center=(cx - left, cy - top), resample=Image.Resampling.BICUBIC)

    # paste the appropriate color, with the text transparency mask
    image.paste(Image.new("RGBA", mask.size, fill), (left, top), mask)
