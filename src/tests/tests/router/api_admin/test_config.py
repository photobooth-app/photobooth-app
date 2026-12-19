import json
from unittest.mock import patch

from fastapi.testclient import TestClient

from photobooth.appconfig import AppConfig, appconfig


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
