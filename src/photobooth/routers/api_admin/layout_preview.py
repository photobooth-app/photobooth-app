"""Render an unsaved action with editor samples or a test photo, outside the capture and gallery lifecycle."""

import logging
from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Response, UploadFile
from pydantic import ValidationError

from ...container import container
from ...services.action_editor import LayoutConfig
from ...services.config.groups.actions import CollageProcessing, SingleImageProcessing
from ...utils.exceptions import LayoutInvalidError, LayoutRenderBusyError

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/layout-preview", tags=["admin"])


def _respond(kind: Literal["image", "collage"], draft: str, render: Callable[[LayoutConfig], bytes]) -> Response:
    try:
        config = (SingleImageProcessing if kind == "image" else CollageProcessing).model_validate_json(draft)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid layout or missing asset.") from exc

    try:
        return Response(render(config), media_type="image/jpeg", headers={"Cache-Control": "no-store"})
    except LayoutInvalidError as exc:
        raise HTTPException(422, str(exc)) from exc
    except LayoutRenderBusyError as exc:
        raise HTTPException(429, str(exc)) from exc
    except Exception as exc:
        logger.exception("Could not render layout")
        raise HTTPException(500, "Could not render layout.") from exc


@router.post("/{kind}", response_class=Response, responses={200: {"content": {"image/jpeg": {}}}})
def render_layout(
    kind: Literal["image", "collage"],
    draft: Annotated[str, Form()],
    samples: Annotated[list[UploadFile], File()],
):
    return _respond(kind, draft, lambda config: container.action_editor_service.preview(config, [sample.file for sample in samples]))


@router.post("/{kind}/test-shoot", response_class=Response, responses={200: {"content": {"image/jpeg": {}}}})
def test_shoot(
    kind: Literal["image", "collage"],
    draft: Annotated[str, Form()],
    countdown: Annotated[float, Form(ge=0, le=20, description="Seconds to wait before the photo is taken.")] = 0,
):
    """Take a photo now and render the draft with it. Nothing is saved or added to the gallery."""
    return _respond(kind, draft, lambda config: container.action_editor_service.test_shoot(config, countdown))
