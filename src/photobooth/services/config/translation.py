"""Translate the titles, descriptions, labels and save messages of the configuration.

Keys name the model and field declaring a text, e.g. app.Watermark.image.description, so rewording the English keeps
the key. locales/en-US.json is the source for the translation and is written by translation_export, the other files
there come from Crowdin. A missing text stays English.
"""

import json
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import Any

from . import messages

LOCALES = Path(__file__).with_name("locales")
MESSAGE_KEYS = {text: f"message.{name}" for name, text in vars(messages).items() if name.isupper()}

# gets the key and the English text, returns the text to show
Translator = Callable[[str, str], str]


def config_prefix(config: type) -> str:
    """app for the appconfig, the name of the plugin for its config."""
    parts = config.__module__.split(".")
    return "app" if parts[-1] == "appconfig_" else parts[-2]


def _apply(container: dict[str, Any], entry: str, key: str, translate: Translator):
    if container.get(entry):
        container[entry] = translate(key, container[entry])


def _translate_field(field: dict[str, Any], key: str, translate: Translator):
    if "const" in field or field.get("ui_schema_extra", {}).get("config_id"):
        return  # managed by the form, never shown

    _apply(field, "title", f"{key}.title", translate)
    _apply(field, "description", f"{key}.description", translate)

    extra = field.get("ui_schema_extra", {})
    _apply(extra, "label", f"{key}.label", translate)

    # choices of a reference are the same for every field using it
    reference = extra.get("reference", {})
    if "sources" in reference:
        reference["sources"] = {path: translate(f"reference.source.{path}", label) for path, label in reference["sources"].items()}
    if "fixed" in reference:
        reference["fixed"] = {
            translate(f"reference.group.{group}", group): {value: translate(f"reference.entry.{value}", label) for value, label in entries.items()}
            for group, entries in reference["fixed"].items()
        }


def translate_model(model: dict[str, Any], key: str, translate: Translator, *, variant: bool = False):
    """Texts of one model in a schema which still refers to its models by $ref.

    The description of a model is its docstring and only shown if the user chooses between models.
    """
    _apply(model, "title", f"{key}._title", translate)
    if variant:
        _apply(model, "description", f"{key}._description", translate)
    for name, field in model.get("properties", {}).items():
        _translate_field(field, f"{key}.{name}", translate)


def _variants(node: Any) -> Iterator[str]:
    """Names of the models which are part of a union."""
    if isinstance(node, dict):
        yield from (branch["$ref"].rsplit("/", 1)[-1] for branch in node.get("oneOf", []) if "$ref" in branch)
        node = list(node.values())
    if isinstance(node, list):
        for value in node:
            yield from _variants(value)


def translate_schema(schema: dict[str, Any], prefix: str, translate: Translator):
    """Change the schema in place. Pass a deep copy: pydantic shares field metadata between schemas.

    References must not be inlined yet, the keys are made of the model names.
    """
    _apply(schema.get("ui_schema_extra", {}), "label", f"{prefix}._label", translate)
    for name, field in schema["properties"].items():
        _translate_field(field, f"{prefix}.{name}", translate)
    variants = set(_variants(schema))
    for name, model in schema.get("$defs", {}).items():
        translate_model(model, f"{prefix}.{name}", translate, variant=name in variants)


@cache
def _translations() -> dict[str, dict[str, str]]:
    # English is taken from the code, the file may be older
    return {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in LOCALES.glob("*.json") if not path.stem.startswith("en-")}


def translator(language: str | None) -> Translator:
    """For a language like de-DE, or another variant of it if that one is missing."""
    translations = _translations()
    texts: dict[str, str] = {}
    if language:
        base = language.split("-")[0]
        variants = (translations[name] for name in sorted(translations) if name.split("-")[0] == base)
        texts = translations.get(language) or next(variants, {})

    return lambda key, english: texts.get(key) or english


def translate_message(message: str, language: str | None) -> str:
    key = MESSAGE_KEYS.get(message)
    return translator(language)(key, message) if key else message
