import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from photobooth.appconfig import AppConfig, appconfig
from photobooth.container import container
from photobooth.services.sse import sse_service


def test_admin_config_includes_signing_secret(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/config/app")
    assert response.status_code == 200

    assert AppConfig.model_validate(response.json()).misc.secret == appconfig.misc.secret


def test_config_getschema(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/config/app/schema")
    assert response.status_code == 200


def test_list_configurable(client_authenticated: TestClient):
    response = client_authenticated.get("/admin/config/list")
    assert response.status_code == 200


def test_config_post_validationerror(client_authenticated: TestClient):
    config_dict = json.loads(AppConfig().model_dump_json())
    # set illegal setting, that provokes validation error
    config_dict["common"]["logging_level"] = "illegalsetting"

    response = client_authenticated.patch("/admin/config/app", json=config_dict)

    assert response.status_code == 422

    # config is changed by this command - revert it do avoid affecting other tests.
    AppConfig().deleteconfig()


def test_config_patch(client_authenticated: TestClient):
    # jsonify using pydantic's json function, because fastapi cannot convert all types (like Color)
    config_dict = json.loads(AppConfig().model_dump_json(context={"secrets_is_allowed": True}))

    response = client_authenticated.patch("/admin/config/app", json=config_dict)
    assert response.status_code == 200

    # config is changed by this command - revert it do avoid affecting other tests.
    AppConfig().deleteconfig()


@patch("os.remove")
def test_config_reset(mock_remove, client_authenticated: TestClient):
    response = client_authenticated.delete("/admin/config/app")

    assert response.status_code == 200

    # check os.remove was invoked
    mock_remove.assert_called()


def test_config_changes_are_applied_and_announced(client_authenticated: TestClient):
    # the active config, a freshly built one would change the signing secret and invalidate the token
    config_dict = client_authenticated.get("/admin/config/app").json()
    plugin = client_authenticated.get("/admin/config/list").json()[1]

    with patch.object(sse_service, "dispatch_event") as mock_dispatch, patch.object(container, "reload") as mock_reload:

        def notifications() -> int:
            return sum(call.args[0].event == "ConfigChanged" for call in mock_dispatch.call_args_list)

        assert client_authenticated.patch("/admin/config/app", json=config_dict).status_code == 200
        assert (mock_reload.call_count, notifications()) == (1, 1)

        with patch("os.remove"):  # resetting shall not delete config files
            assert client_authenticated.delete("/admin/config/app").status_code == 200
            assert (mock_reload.call_count, notifications()) == (2, 2)
            # the services use plugin configs, the clients do not
            assert client_authenticated.delete(f"/admin/config/{plugin}").status_code == 200
            assert (mock_reload.call_count, notifications()) == (3, 2)

        # a rejected config changes nothing
        config_dict["common"]["logging_level"] = "illegalsetting"
        assert client_authenticated.patch("/admin/config/app", json=config_dict).status_code == 422
        assert (mock_reload.call_count, notifications()) == (3, 2)

    # config is changed by this test - revert it to avoid affecting other tests.
    AppConfig().deleteconfig()


def test_config_patch_rejects_legacy_camera_indices(client_authenticated: TestClient):
    response = client_authenticated.patch("/admin/config/app", json={"cameras": {"index_backend_video": 0}})
    assert response.status_code == 422
    assert "backend IDs" in response.text


def test_config_patch_does_not_migrate_idless_backends(client_authenticated: TestClient):
    camera = {"backend_config": {"backend_type": "VirtualCamera"}}
    response = client_authenticated.patch("/admin/config/app", json={"cameras": {"group_backends": [camera]}})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["cameras", "group_backends", 0, "id"]


def test_config_patch_rejects_nested_triggers(client_authenticated: TestClient):
    row = appconfig.actions.image[0].model_dump(mode="json")
    row["trigger"] = {}
    response = client_authenticated.patch("/admin/config/app", json={"actions": {"image": [row]}})
    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["actions", "image", 0]


def test_patch_trigger_switch_preserves_factory_bindings(client: TestClient, tmp_path, monkeypatch):
    with monkeypatch.context() as patch_config:
        patch_config.setitem(AppConfig.model_config, "json_file", tmp_path / "fresh.json")
        appconfig.__init__()
        token = client.post("/admin/auth/token", data={"username": "admin", "password": "0000"}).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        original = appconfig.triggers.model_copy(deep=True)
        response = client.patch("/admin/config/app", json={"triggers": {"keyboard_input_enabled": True}}, headers=headers)
        assert response.status_code == 200
        assert appconfig.triggers == original.model_copy(update={"keyboard_input_enabled": True})
        response = client.patch("/admin/config/app", json={"triggers": {"keyboard": []}}, headers=headers)
        assert response.status_code == 200
        assert appconfig.triggers.keyboard == []
        assert appconfig.triggers.buttons == original.buttons
    appconfig.__init__()
