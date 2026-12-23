import ast
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from photobooth.appconfig import AppConfig
from photobooth.services.config import messages, translation
from photobooth.services.config.translation import LOCALES, translate_message, translator
from photobooth.services.config.translation_export import OUTPUT, _plugin_configs, collect_texts

SOURCE = json.loads(OUTPUT.read_text(encoding="utf-8"))


@pytest.fixture
def german(tmp_path, monkeypatch):
    """Own texts, the tests must not depend on the wording which comes from Crowdin."""
    texts = {
        "app._label": "App",
        "app.cameras.label": "Kameras",
        "app.common.label": "Allgemein",
        "app.GroupCameras.retry_capture.title": "Aufnahmeversuche",
        "reference.entry.system.reboot": "Neustart",
        "message.TRIGGER_KEY_MISSING": "Wählen Sie eine Taste.",
        "message.CAMERA_BACKEND_NONE_ENABLED": "Aktivieren Sie mindestens ein Kamera-Backend.",
    }
    (tmp_path / "de-DE.json").write_text(json.dumps(texts), encoding="utf-8")
    monkeypatch.setattr(translation, "LOCALES", tmp_path)
    translation._translations.cache_clear()
    yield
    translation._translations.cache_clear()


def test_texts_for_translation_are_up_to_date():
    assert SOURCE == collect_texts(), "configuration texts changed, run: uv run python -m photobooth.services.config.translation_export"


@pytest.mark.parametrize("path", sorted(LOCALES.glob("*.json")), ids=lambda path: path.stem)
def test_translations_keep_placeholders(path: Path):
    def placeholders(text: str):
        return set(re.findall(r"\{+\w+\}+", text))

    for key, text in json.loads(path.read_text(encoding="utf-8")).items():
        if key in SOURCE and text:
            assert placeholders(text) == placeholders(SOURCE[key]), key


@pytest.mark.parametrize("config", [AppConfig, *_plugin_configs()])
def test_navigation_has_labels(config):
    schema = config.model_json_schema()

    assert schema["ui_schema_extra"]["label"]
    assert all(field["ui_schema_extra"]["label"] for field in schema["properties"].values())


def test_schema_is_translated_without_changing_shared_metadata(german):
    config = AppConfig()
    english = config.get_schema()

    german = config.get_schema("de-DE")
    cameras = german["properties"]["cameras"]
    gpio = german["properties"]["triggers"]["properties"]["gpio"]["items"]["properties"]["action_id"]

    assert cameras["ui_schema_extra"]["label"] == "Kameras"
    assert cameras["properties"]["retry_capture"]["title"] == "Aufnahmeversuche"
    assert gpio["ui_schema_extra"]["reference"]["fixed"]["System"]["system.reboot"] == "Neustart"
    assert config.get_schema() == english


@pytest.mark.parametrize(
    ("language", "expected"),
    [("de-DE", "Kameras"), ("de-CH", "Kameras"), ("de", "Kameras"), ("en-GB", "Cameras"), ("xx-XX", "Cameras"), (None, "Cameras"), ("..", "Cameras")],
)
def test_language_falls_back(german, language, expected):
    assert translator(language)("app.cameras.label", "Cameras") == expected


def test_messages_are_translated(german):
    assert translate_message(messages.TRIGGER_KEY_MISSING, "de-DE") == "Wählen Sie eine Taste."
    assert translate_message("Input should be a valid string", "de-DE") == "Input should be a valid string"


def test_save_issues_use_the_message_constants():
    """A literal would not be exported for translation."""
    package = OUTPUT.parents[3]
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "SaveIssue":
                assert not isinstance(node.args[1], ast.Constant), f"{path}:{node.lineno}"


def test_api_answers_in_the_requested_language(german, client_authenticated: TestClient):
    client = client_authenticated
    config = client.get("/admin/config/app").json()
    config["cameras"]["group_backends"] = []

    labels = client.get("/admin/config/labels?lang=de-DE").json()
    schema = client.get("/admin/config/app/schema?lang=de-DE").json()
    rejected = client.patch("/admin/config/app?lang=de-DE", json=config)

    assert labels["app"] == "App"
    assert schema["properties"]["common"]["ui_schema_extra"]["label"] == "Allgemein"
    assert rejected.status_code == 422
    assert "Aktivieren Sie mindestens ein Kamera-Backend." in [error["msg"] for error in rejected.json()["detail"]]
