from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from photobooth.appconfig import AppConfig, appconfig

FRAME = "userdata/demoassets/frames/frame_image_photobooth-app.png"


@pytest.fixture(autouse=True)
def fresh_config(tmp_path: Path, monkeypatch) -> Generator[Path, None, None]:
    with monkeypatch.context() as patch_config:
        patch_config.setitem(AppConfig.model_config, "json_file", tmp_path / "config.json")
        appconfig.__init__()
        yield tmp_path / "config.json"
    appconfig.__init__()


def test_requires_authentication(client: TestClient):
    response = client.post("/admin/actions/image", json={"name": "Wedding", "processing": {}}, headers={"Authorization": ""})
    assert response.status_code == 401


def test_create_image_action_with_default_button(client_authenticated: TestClient, fresh_config: Path):
    draft = {"name": "Wedding", "processing": {"img_frame": {"enable": True, "image": FRAME}}}
    response = client_authenticated.post("/admin/actions/image", json=draft)
    assert response.status_code == 201, response.text

    action_id = response.json()["id"]
    persisted = AppConfig()  # read again from file
    assert fresh_config.is_file()
    kind, action = persisted.resolve_action(action_id)
    assert (kind, action.name, action.processing.img_frame.image) == ("image", "Wedding", Path(FRAME))
    assert len(persisted.actions.image) == 2  # the factory action is kept
    buttons = [button for button in persisted.triggers.buttons if button.action_id == action_id]
    assert [(button.title, button.icon) for button in buttons] == [("Wedding", "photo_camera")]


def test_create_collage_action_with_custom_button(client_authenticated: TestClient):
    draft = {
        "name": "Strip",
        "processing": {"merge_definition": [{}]},
        "jobcontrol": {"countdown_capture": 5},
        "button": {"title": "Photo strip", "icon": "star"},
    }
    response = client_authenticated.post("/admin/actions/collage", json=draft)
    assert response.status_code == 201, response.text
    kind, action = appconfig.resolve_action(response.json()["id"])
    assert (kind, action.jobcontrol.countdown_capture) == ("collage", 5)
    assert (appconfig.triggers.buttons[-1].title, appconfig.triggers.buttons[-1].icon) == ("Photo strip", "star")


def test_create_keeps_secrets(client_authenticated: TestClient):
    secret, password = appconfig.misc.secret, appconfig.common.admin_password
    assert client_authenticated.post("/admin/actions/image", json={"name": "Wedding", "processing": {}}).status_code == 201
    assert (appconfig.misc.secret, appconfig.common.admin_password) == (secret, password)


def test_update_keeps_unspecified_settings(client_authenticated: TestClient):
    created = {"name": "Wedding", "processing": {}, "jobcontrol": {"countdown_capture": 7}}
    action_id = client_authenticated.post("/admin/actions/image", json=created).json()["id"]
    buttons = appconfig.triggers.model_copy(deep=True).buttons

    draft = {"name": "Birthday", "processing": {"fill_background_enable": True}}
    response = client_authenticated.put(f"/admin/actions/image/{action_id}", json=draft)
    assert response.status_code == 200, response.text
    _, action = appconfig.resolve_action(action_id)
    assert (action.name, action.processing.fill_background_enable, action.jobcontrol.countdown_capture) == ("Birthday", True, 7)
    assert appconfig.triggers.buttons == buttons

    response = client_authenticated.put(f"/admin/actions/image/{action_id}", json={**draft, "button": {"title": "Party"}})
    assert response.status_code == 200, response.text
    assert len(appconfig.triggers.buttons) == len(buttons)
    assert appconfig.triggers.buttons[-1].title == "Party"


def test_update_unknown_or_other_kind(client_authenticated: TestClient):
    draft = {"name": "Wedding", "processing": {}}
    assert client_authenticated.put("/admin/actions/image/Unknown1", json=draft).status_code == 404
    collage_id = appconfig.actions.collage[0].id
    assert client_authenticated.put(f"/admin/actions/image/{collage_id}", json=draft).status_code == 404


@pytest.mark.parametrize(
    "processing",
    [{"img_frame": {"enable": True}}, {"img_background_file": __file__}, {"image_filter": "Unknown.filter"}],
)
def test_invalid_draft_is_not_saved(client_authenticated: TestClient, fresh_config: Path, processing: dict):
    response = client_authenticated.post("/admin/actions/image", json={"name": "Wedding", "processing": processing})
    assert response.status_code == 422
    assert not fresh_config.exists()
