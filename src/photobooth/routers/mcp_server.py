"""MCP server that lets an AI agent assist the operator to set up actions. A thin layer on top of the action editor service."""

import secrets
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from mcp.server import MCPServer
from mcp.server.mcpserver import Context, Image
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from PIL import Image as PILImage
from pydantic import BaseModel, Field, ValidationError
from starlette.types import ASGIApp, Receive, Scope, Send

from .. import services
from ..appconfig import appconfig
from ..container import container
from ..services.action_editor import CollageActionDraft, ImageActionDraft, LayoutConfig
from ..services.config.action_ids import UnknownActionError
from ..services.config.groups.actions import CollageProcessing, MultiImageJobControl, SingleImageJobControl, SingleImageProcessing
from ..utils.exceptions import LayoutInvalidError, LayoutRenderBusyError

SAMPLE_PHOTO = Path(services.__path__[0], "backends/assets/backend_virtualcamera/video/hires.jpg")
IMAGE_LENGTH = 1280  # enough for the agent to judge a layout
UPLOAD_LINK_TTL_SECONDS = 10 * 60
UPLOAD_MAX_BYTES = 50 * 1024 * 1024

INSTRUCTIONS = """\
You assist the operator of a photobooth to set up capture actions: single images and collages with frames, backgrounds, texts and logos.

Workflow:
1. Look at existing actions (list_actions, get_action) and files (list_assets, view_image). To add a file of the operator use create_upload_link.
2. Read get_layout_schema once per kind, then compose the layout. Positions are pixels of the final image. A frame defines the size of
   the final image and shows the photo in its transparent area. Most features have a separate "enable" setting that is off by default.
3. Check the layout using preview_layout and correct it until texts are readable and no faces or important parts are covered.
4. Ask the operator to get in front of the camera, then use test_shoot and let the operator judge the result.
5. Use save_action only after the operator approved the result.
"""

Kind = Literal["image", "collage"]
Layout = Annotated[dict[str, Any], Field(description="The complete layout as described by get_layout_schema. Omitted settings use their default.")]

LAYOUTS: dict[Kind, type[SingleImageProcessing] | type[CollageProcessing]] = {"image": SingleImageProcessing, "collage": CollageProcessing}
JOB_SETTINGS: dict[Kind, type[SingleImageJobControl] | type[MultiImageJobControl]] = {"image": SingleImageJobControl, "collage": MultiImageJobControl}
DRAFTS: dict[Kind, type[ImageActionDraft] | type[CollageActionDraft]] = {"image": ImageActionDraft, "collage": CollageActionDraft}


class ActionSummary(BaseModel):
    id: str
    kind: str
    name: str
    buttons: list[str] = Field(description="Titles of the enabled home screen or gallery buttons.")
    editable: bool = Field(description="Only image and collage actions can be previewed and changed.")


class ActionDetails(BaseModel):
    kind: Kind
    name: str
    layout: dict[str, Any]
    job_settings: dict[str, Any]


@dataclass
class UploadRequest:
    filename: str
    expires_at: float


upload_requests: dict[str, UploadRequest] = {}


def _error(exc: Exception) -> ToolError:
    """The agent gets a message only if it can do something about it. Other exceptions are logged by the server."""
    if isinstance(exc, ValidationError):
        return ToolError("\n".join(f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors()))
    if isinstance(exc, UnknownActionError):
        return ToolError(f"There is no such action: {exc}")
    return ToolError(str(exc))


EXPECTED_ERRORS = (ValidationError, UnknownActionError, LayoutInvalidError, LayoutRenderBusyError)


def _parse_layout(kind: Kind, layout: dict[str, Any]) -> LayoutConfig:
    # The config ignores unknown settings, but the agent needs to know if it made up one.
    return LAYOUTS[kind].model_validate(layout, extra="forbid")


def _image_result(image: PILImage.Image, text: str) -> list[str | Image]:
    width, height = image.size
    image.thumbnail((IMAGE_LENGTH, IMAGE_LENGTH))
    buffer = BytesIO()
    if image.mode == "RGBA":
        image.save(buffer, "PNG")
    else:
        image.save(buffer, "JPEG", quality=85)
    size = f"Full size {width}x{height} px, positions refer to it. Shown as {image.width}x{image.height} px."
    return [f"{text} {size}", Image(data=buffer.getvalue(), format="png" if image.mode == "RGBA" else "jpeg")]


def list_actions() -> list[ActionSummary]:
    """List all actions of the photobooth."""
    buttons = [button for button in appconfig.triggers.buttons if button.enabled]
    return [
        ActionSummary(
            id=action.id,
            kind=kind,
            name=action.name,
            buttons=[button.title for button in buttons if button.action_id == action.id],
            editable=kind in LAYOUTS,
        )
        for kind, actions in appconfig.action_lists()
        for action in actions
    ]


def get_action(action_id: str) -> ActionDetails:
    """Get layout and job settings of an image or collage action, for example to change it or to use it as a template."""
    try:
        kind, action = appconfig.resolve_action(action_id)
    except UnknownActionError as exc:
        raise _error(exc) from exc
    if kind not in LAYOUTS:
        raise ToolError(f"Actions of type {kind} are not supported.")
    return ActionDetails(
        kind=kind,
        name=action.name,
        layout=action.processing.model_dump(mode="json"),
        job_settings=action.jobcontrol.model_dump(mode="json"),
    )


def get_layout_schema(kind: Kind) -> dict[str, Any]:
    """Get the JSON schemas of the layout and the job settings (countdown, approval). Read it before composing a layout."""
    return {"layout": LAYOUTS[kind].model_json_schema(), "job_settings": JOB_SETTINGS[kind].model_json_schema()}


def list_assets() -> list[str]:
    """List images and fonts that can be used in layouts."""
    return [path.as_posix() for path in container.action_editor_service.list_assets()]


def view_image(path: str) -> list[str | Image]:
    """Look at an image from list_assets, including its size and transparent area. Use it for every frame before placing texts."""
    try:
        asset = container.action_editor_service.inspect_image(Path(path))
    except EXPECTED_ERRORS as exc:
        raise _error(exc) from exc
    if asset.transparent_area:
        left, top, right, bottom = asset.transparent_area
        text = f"Transparent area: pos_x={left}, pos_y={top}, width={right - left}, height={bottom - top}."
    else:
        text = "No transparent area, so it cannot be used as frame."
    return _image_result(asset.image if asset.transparent_area else asset.image.convert("RGB"), text)


def create_upload_link(filename: Annotated[str, Field(description="For example wedding-frame.png")], ctx: Context) -> str:
    """Get a link to upload one image or font of the operator to the photobooth."""
    now = time.monotonic()
    for token in [token for token, request in upload_requests.items() if request.expires_at < now]:
        upload_requests.pop(token, None)

    token = secrets.token_urlsafe(32)
    upload_requests[token] = UploadRequest(filename, now + UPLOAD_LINK_TTL_SECONDS)
    host = (ctx.headers or {}).get("host", "")
    return (
        f"Upload the file within {UPLOAD_LINK_TTL_SECONDS // 60} minutes, the link works once:\n"
        f'curl --fail-with-body -T "<local file>" "http://{host}/mcp/upload/{token}"\n'
        "The response contains the path to use in layouts. "
        "If you cannot run commands, ask the operator to upload the file to userdata using the file manager in the admin dashboard."
    )


def preview_layout(kind: Kind, layout: Layout) -> list[str | Image]:
    """Render a layout with a sample photo of three people. Nothing is saved and the camera is not used."""
    try:
        config = _parse_layout(kind, layout)
        with SAMPLE_PHOTO.open("rb") as sample:
            result = container.action_editor_service.preview(config, [sample])
    except EXPECTED_ERRORS as exc:
        raise _error(exc) from exc
    return _image_result(PILImage.open(BytesIO(result)), "Preview with a sample photo.")


def test_shoot(
    kind: Kind,
    layout: Layout,
    countdown: Annotated[float, Field(ge=0, le=20, description="Seconds until the photo is taken. It is not displayed on the photobooth.")] = 5,
) -> list[str | Image]:
    """Take a photo with the camera of the photobooth and render the layout with it. Tell the operator before, so people are in position.

    The photo is not saved. In collages the same photo is used for every capture."""
    try:
        result = container.action_editor_service.test_shoot(_parse_layout(kind, layout), countdown)
    except EXPECTED_ERRORS as exc:
        raise _error(exc) from exc
    except Exception as exc:
        raise ToolError(f"The test shoot failed, check the camera: {exc}") from exc
    return _image_result(PILImage.open(BytesIO(result)), "Test photo.")


def save_action(
    kind: Kind,
    name: str,
    layout: Layout,
    action_id: Annotated[str | None, Field(description="Action to change. Omit it to create a new action.")] = None,
    job_settings: Annotated[dict[str, Any] | None, Field(description="Only the settings to change, see get_layout_schema.")] = None,
    button_title: Annotated[str | None, Field(description="Title of the home screen button. New actions use the name by default.")] = None,
    button_icon: Annotated[str | None, Field(description="Material icon name of the home screen button.")] = None,
) -> str:
    """Create or change an action for the guests, including its button. Use it only after the operator approved the result."""
    draft: dict[str, Any] = {"name": name, "processing": layout}
    if button := {key: value for key, value in (("title", button_title), ("icon", button_icon)) if value is not None}:
        draft["button"] = button
    try:
        if job_settings:
            current = appconfig.resolve_action(action_id)[1].jobcontrol.model_dump(mode="json") if action_id else {}
            draft["jobcontrol"] = {**current, **job_settings}
        action = DRAFTS[kind].model_validate(draft, extra="forbid")
        if action_id:
            container.action_editor_service.update_action(action_id, action)
            return f"Changed action {action_id}."
        return f"Created action {container.action_editor_service.create_action(action)}."
    except EXPECTED_ERRORS as exc:
        raise _error(exc) from exc


def _create_server() -> MCPServer:
    server = MCPServer(
        "photobooth-app",
        instructions=INSTRUCTIONS,
        version=version("photobooth-app"),
        log_level=None,  # otherwise it configures the root logger
        subscriptions=False,  # nothing changes at runtime and an open subscription stream would delay the shutdown
    )
    read_only = ToolAnnotations(read_only_hint=True)
    for tool in (list_actions, get_action, get_layout_schema, list_assets, view_image, preview_layout):
        server.add_tool(tool, annotations=read_only)
    for tool in (create_upload_link, test_shoot):
        server.add_tool(tool, annotations=ToolAnnotations(destructive_hint=False))
    server.add_tool(save_action, annotations=ToolAnnotations(destructive_hint=True))
    return server


class McpEndpoint:
    """Checks the API key on every request, so changed settings apply immediately."""

    def __init__(self):
        self._app: ASGIApp | None = None

    @asynccontextmanager
    async def run(self) -> AsyncGenerator[None]:
        server = _create_server()  # new on every start, because a session manager runs only once
        app = server.streamable_http_app(
            stateless_http=True,
            json_response=True,
            # The check protects servers without authentication. The host is unknown here, because the booth is accessed by name or IP.
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        async with server.session_manager.run():
            self._app = app
            try:
                yield
            finally:
                self._app = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = self._app
        request = Request(scope, receive)
        if error := self._reject(request):
            app = error
        elif app is None:
            app = Response(status_code=503)
        await app(scope, receive, send)

    @staticmethod
    def _reject(request: Request) -> Response | None:
        api_key = appconfig.misc.mcp_api_key.get_secret_value()
        if not api_key:
            return JSONResponse({"detail": "MCP is disabled. Set an API key in the settings to enable it."}, status.HTTP_404_NOT_FOUND)

        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not secrets.compare_digest(token.strip().encode(), api_key.encode()):
            return JSONResponse({"detail": "Invalid API key."}, status.HTTP_401_UNAUTHORIZED, headers={"WWW-Authenticate": "Bearer"})

        if request.method != "POST":
            # There are no messages without request. An open event stream would only delay the shutdown.
            return Response(status_code=status.HTTP_405_METHOD_NOT_ALLOWED, headers={"Allow": "POST"})
        return None


mcp_endpoint = McpEndpoint()
mcp_upload_router = APIRouter(prefix="/mcp/upload", tags=["mcp"])


@mcp_upload_router.put("/{token}", status_code=status.HTTP_201_CREATED)
async def api_upload_asset(token: str, request: Request) -> dict[str, str]:
    """Authorized by the unguessable, short-lived token in the link that only agents with API key can create."""
    upload = upload_requests.pop(token, None)
    if not upload or upload.expires_at < time.monotonic() or not appconfig.misc.mcp_api_key.get_secret_value():
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The upload link is invalid or expired.")

    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > UPLOAD_MAX_BYTES:
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "The file is too large.")
    try:
        path = await run_in_threadpool(container.action_editor_service.add_asset, upload.filename, bytes(data))
    except LayoutInvalidError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    return {"path": path.as_posix()}
