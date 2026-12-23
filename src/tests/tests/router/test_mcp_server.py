import base64
import json
from collections.abc import Generator
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr

from photobooth.appconfig import AppConfig, appconfig
from photobooth.container import container
from photobooth.routers import mcp_server
from photobooth.services.config.groups.misc import GroupMisc

URL = "http://test/mcp"
API_KEY = "0123456789abcdef"
FRAME = "userdata/demoassets/frames/frame_image_photobooth-app.png"


@pytest.fixture(autouse=True)
def fresh_config(tmp_path: Path, monkeypatch) -> Generator[None, None, None]:
    with monkeypatch.context() as patch_config:
        patch_config.setitem(AppConfig.model_config, "json_file", tmp_path / "config.json")
        appconfig.__init__()
        appconfig.misc.mcp_api_key = SecretStr(API_KEY)
        yield
    appconfig.__init__()


def request(client: TestClient, method: str, params: dict[str, Any], key: str = API_KEY):
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json, text/event-stream"}
    return client.post(URL, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, headers=headers)


def call(client: TestClient, tool: str, error: bool = False, **arguments) -> list[dict[str, Any]]:
    response = request(client, "tools/call", {"name": tool, "arguments": arguments})
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result.get("isError", False) is error, result
    return result["content"]


def image_size(content: list[dict[str, Any]]) -> tuple[int, int]:
    assert [block["type"] for block in content] == ["text", "image"]
    with Image.open(BytesIO(base64.b64decode(content[1]["data"]))) as image:
        return image.size


def test_disabled_without_key(client: TestClient):
    appconfig.misc.mcp_api_key = SecretStr("")
    assert request(client, "tools/list", {}, key="").status_code == 404


def test_requires_api_key(client: TestClient):
    assert request(client, "tools/list", {}, key="wrong").status_code == 401
    token = client.post("/admin/auth/token", data={"username": "admin", "password": "0000"}).json()["access_token"]
    assert request(client, "tools/list", {}, key=token).status_code == 401
    assert client.get(URL, headers={"Authorization": f"Bearer {API_KEY}"}).status_code == 405


def test_api_key_is_no_admin_login(client: TestClient):
    assert client.get("/admin/config/app", headers={"Authorization": f"Bearer {API_KEY}"}).status_code == 401


def test_api_key_setting(client_authenticated: TestClient):
    assert GroupMisc().mcp_api_key.get_secret_value() == ""
    response = client_authenticated.patch("/admin/config/app", json={"misc": {"mcp_api_key": "short"}})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["misc", "mcp_api_key"]


def test_api_key_is_masked_in_public_config(client: TestClient):
    response = client.get("/config")
    assert response.status_code == 200
    assert API_KEY not in response.text


def test_initialize_and_list_tools(client: TestClient):
    params = {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}
    assert "test_shoot" in request(client, "initialize", params).json()["result"]["instructions"]
    tools = {tool["name"]: tool for tool in request(client, "tools/list", {}).json()["result"]["tools"]}
    assert set(tools) == {
        "list_actions",
        "get_action",
        "get_layout_schema",
        "list_assets",
        "view_image",
        "create_upload_link",
        "preview_layout",
        "test_shoot",
        "save_action",
    }
    assert all(tool["description"] for tool in tools.values())


def test_no_subscriptions(client: TestClient):
    # A subscription stream stays open until the client disconnects, so the app would not stop on the first Ctrl+C.
    version = "2026-07-28"
    method = "subscriptions/listen"
    meta = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    response = client.post(
        URL,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": {"notifications": {"toolsListChanged": True}, "_meta": meta}},
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": version,
            "Mcp-Method": method,
        },
    )
    assert response.json()["error"]["code"] == -32601  # method not found


def test_saved_action_can_be_read_and_changed(client: TestClient):
    layout = {"img_frame": {"enable": True, "image": FRAME}}
    text = call(client, "save_action", kind="image", name="Wedding", layout=layout, job_settings={"countdown_capture": 7})[0]["text"]
    action_id = text.split()[-1].rstrip(".")
    listed = [json.loads(block["text"]) for block in call(client, "list_actions")]
    assert {"id": action_id, "kind": "image", "name": "Wedding", "buttons": ["Wedding"], "editable": True} in listed

    details = json.loads(call(client, "get_action", action_id=action_id)[0]["text"])
    assert details["job_settings"]["countdown_capture"] == 7
    details["layout"]["fill_background_enable"] = True
    call(client, "save_action", kind="image", name="Party", layout=details["layout"], action_id=action_id, button_title="Party")
    _, action = appconfig.resolve_action(action_id)
    assert (action.name, action.processing.fill_background_enable, action.jobcontrol.countdown_capture) == ("Party", True, 7)
    button = appconfig.triggers.buttons[-1]
    assert (button.action_id, button.title, button.icon) == (action_id, "Party", "photo_camera")


def test_errors_are_helpful(client: TestClient):
    misspelled = {"elements": [{"type": "text", "txt": "Hi"}]}
    assert "elements.0.text.txt" in call(client, "preview_layout", error=True, kind="image", layout=misspelled)[0]["text"]
    no_file = {"img_frame": {"enable": True}}
    assert "Choose a frame image" in call(client, "preview_layout", error=True, kind="image", layout=no_file)[0]["text"]
    outside = {"img_background_file": __file__}
    assert "inside userdata" in call(client, "preview_layout", error=True, kind="image", layout=outside)[0]["text"]
    assert "no such action" in call(client, "get_action", error=True, action_id="Unknown1")[0]["text"]
    assert "not supported" in call(client, "get_action", error=True, action_id=appconfig.actions.video[0].id)[0]["text"]
    before = appconfig.actions.model_copy(deep=True)
    call(client, "save_action", error=True, kind="image", name="Wedding", layout=misspelled)
    assert appconfig.actions == before


@pytest.mark.parametrize("kind", ["image", "collage"])
def test_schema_describes_layout(client: TestClient, kind: str):
    schema = json.loads(call(client, "get_layout_schema", kind=kind)[0]["text"])
    assert "watermark" in schema["layout"]["properties"]
    assert "countdown_capture" in schema["job_settings"]["properties"]


def test_images(client: TestClient):
    assert FRAME in [block["text"] for block in call(client, "list_assets")]
    content = call(client, "view_image", path=FRAME)
    assert "Transparent area: pos_x=" in content[0]["text"]
    assert max(image_size(content)) <= mcp_server.IMAGE_LENGTH
    assert "inside userdata" in call(client, "view_image", error=True, path="config/config.json")[0]["text"]

    layout = {"img_frame": {"enable": True, "image": FRAME}}
    assert max(image_size(call(client, "preview_layout", kind="image", layout=layout))) <= mcp_server.IMAGE_LENGTH
    layout = {"canvas_width": 200, "canvas_height": 100, "merge_definition": [{"width": 100, "height": 100}]}
    assert image_size(call(client, "test_shoot", kind="collage", layout=layout, countdown=0)) == (200, 100)


def test_camera_error(client: TestClient):
    with patch.object(container.acquisition_service, "wait_for_still_file", side_effect=TimeoutError("no photo")):
        assert "no photo" in call(client, "test_shoot", error=True, kind="image", layout={}, countdown=0)[0]["text"]


@pytest.fixture
def uploads(monkeypatch) -> Generator[Path, None, None]:
    folder = Path("userdata/pytest-uploads")
    monkeypatch.setattr("photobooth.services.action_editor.UPLOAD_FOLDER", folder.name)
    yield folder
    for file in folder.glob("*"):
        file.unlink()
    if folder.exists():
        folder.rmdir()


def upload_link(client: TestClient, filename: str) -> str:
    text = call(client, "create_upload_link", filename=filename)[0]["text"]
    return next(part.strip('"') for part in text.split() if part.startswith('"http'))


def png() -> bytes:
    data = BytesIO()
    Image.new("RGBA", (20, 10)).save(data, "PNG")
    return data.getvalue()


def test_upload(client: TestClient, uploads: Path):
    link = upload_link(client, "frame.png")
    assert link.startswith("http://test/mcp/upload/")
    response = client.put(link, content=png())
    assert response.status_code == 201, response.text
    path = response.json()["path"]
    assert path == "userdata/pytest-uploads/frame.png"
    assert path in [block["text"] for block in call(client, "list_assets")]
    assert "width=20, height=10" in call(client, "view_image", path=path)[0]["text"]

    assert client.put(link, content=png()).status_code == 404  # only once
    assert client.put(upload_link(client, "frame.png"), content=png()).status_code == 422  # never replaced


@pytest.mark.parametrize("filename", ["../frame.png", "folder/frame.png", "frame.svg", "frame.html", "font.ttf", "frame.jpg/", ""])
def test_upload_rejects_files(client: TestClient, uploads: Path, filename: str):
    assert client.put(upload_link(client, filename), content=b"no image").status_code == 422
    assert not uploads.exists()


def test_upload_limits(client: TestClient, uploads: Path, monkeypatch):
    link = upload_link(client, "frame.png")
    monkeypatch.setattr(mcp_server, "UPLOAD_MAX_BYTES", 10)
    assert client.put(link, content=png()).status_code == 413
    monkeypatch.setattr(mcp_server, "UPLOAD_LINK_TTL_SECONDS", -1)
    assert client.put(upload_link(client, "frame.png"), content=png()).status_code == 404
    assert not uploads.exists()
