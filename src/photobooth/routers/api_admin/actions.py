"""Create or change a single action without sending the whole configuration."""

from collections.abc import Generator
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel
from pydantic_core import ValidationError

from ...container import container
from ...services.action_editor import CollageActionDraft, ImageActionDraft
from ...services.config.action_ids import UnknownActionError
from ...services.config.config_id import ConfigId
from ...utils.exceptions import LayoutInvalidError

router = APIRouter(prefix="/actions", tags=["admin", "actions"])


class SavedAction(BaseModel):
    id: ConfigId


@contextmanager
def _http_errors() -> Generator[None]:
    try:
        yield
    except UnknownActionError as exc:
        raise HTTPException(404, "Unknown action ID") from exc
    except LayoutInvalidError as exc:
        raise HTTPException(422, str(exc)) from exc
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc


@router.post("/image", status_code=status.HTTP_201_CREATED)
def create_image_action(draft: ImageActionDraft) -> SavedAction:
    with _http_errors():
        return SavedAction(id=container.action_editor_service.create_action(draft))


@router.post("/collage", status_code=status.HTTP_201_CREATED)
def create_collage_action(draft: CollageActionDraft) -> SavedAction:
    with _http_errors():
        return SavedAction(id=container.action_editor_service.create_action(draft))


@router.put("/image/{action_id}")
def update_image_action(action_id: ConfigId, draft: ImageActionDraft) -> SavedAction:
    with _http_errors():
        container.action_editor_service.update_action(action_id, draft)
    return SavedAction(id=action_id)


@router.put("/collage/{action_id}")
def update_collage_action(action_id: ConfigId, draft: CollageActionDraft) -> SavedAction:
    with _http_errors():
        container.action_editor_service.update_action(action_id, draft)
    return SavedAction(id=action_id)
