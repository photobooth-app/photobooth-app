from fastapi.testclient import TestClient

from photobooth.appconfig import AppConfig, appconfig


def test_config_endpoints_ui(client: TestClient):
    response = client.get("/config")
    assert response.status_code == 200

    AppConfig.model_validate(response.json())
    assert response.json()["misc"]["secret"] == "************"
    assert appconfig.misc.secret.get_secret_value() not in response.text
