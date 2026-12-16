from fastapi.testclient import TestClient

from photobooth.appconfig import AppConfig


def test_config_endpoints_ui(client: TestClient):
    response = client.get("/config")
    assert response.status_code == 200

    AppConfig.model_validate(response.json())


def test_config_endpoints_ui_keyboard_navigation_default_disabled(client: TestClient):
    response = client.get("/config")
    assert response.status_code == 200

    hardwareinputoutput = response.json()["hardwareinputoutput"]
    # keyboard navigation is independent from the keyboard triggers and disabled by default
    assert hardwareinputoutput["keyboard_navigation_enabled"] is False
    assert hardwareinputoutput["keyboard_input_enabled"] is False
