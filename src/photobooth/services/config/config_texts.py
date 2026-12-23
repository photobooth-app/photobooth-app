"""Collect the texts of the configuration the admin frontend displays, as the source for their translation.

Update config_texts.en-US.json after changing titles, descriptions or save messages:

    uv run python -m photobooth.services.config.config_texts
"""

import ast
import importlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast, get_args

import jsonref
from pydantic import BaseModel

from .appconfig_ import AppConfig
from .baseconfig import BaseConfig
from .groups import cameras

PACKAGE = Path(__file__).parents[2]
OUTPUT = Path(__file__).with_name("config_texts.en-US.json")


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    return jsonref.replace_refs(model.model_json_schema(), merge_props=True, proxies=False)


def _field_texts(name: str, schema: dict[str, Any]) -> Iterator[str]:
    """Walk a field the way the form renders it."""
    values = [branch for branch in schema.get("anyOf", []) if branch.get("type") != "null"]
    if len(values) == 1:
        schema = {**values[0], **{key: value for key, value in schema.items() if key != "anyOf"}}

    if "const" in schema or schema.get("ui_schema_extra", {}).get("config_id"):
        return  # managed by the form, never shown

    yield schema.get("title") or " ".join(word.capitalize() for word in name.split("_"))
    if schema.get("type") != "object":
        yield schema.get("description", "")

    reference = schema.get("ui_schema_extra", {}).get("reference", {})
    yield from reference.get("sources", {}).values()
    for group, entries in reference.get("fixed", {}).items():
        yield group
        yield from entries.values()

    yield from _child_texts(schema)


def _child_texts(schema: dict[str, Any]) -> Iterator[str]:
    for name, field in schema.get("properties", {}).items():
        yield from _field_texts(name, field)
    if "items" in schema:
        yield from _child_texts(schema["items"])
    for variant in schema.get("oneOf", []):
        yield from _variant_texts(variant)


def _variant_texts(schema: dict[str, Any]) -> Iterator[str]:
    yield schema.get("title", "")
    yield schema.get("description", "")
    yield from _child_texts(schema)


def _plugin_configs() -> Iterator[tuple[str, type[BaseConfig]]]:
    for path in sorted((PACKAGE / "plugins").glob("*/config.py")):
        module = importlib.import_module(f"photobooth.plugins.{path.parent.name}.config")
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, BaseConfig) and value.__module__ == module.__name__:
                yield path.parent.name, value


def _save_messages() -> Iterator[str]:
    """Messages of SaveIssue are fixed strings in functions named *issues or gpio_errors."""
    for path in sorted(PACKAGE.rglob("*.py")):
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(function, ast.FunctionDef) or not (function.name.endswith("issues") or function.name == "gpio_errors"):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and " " in node.value and node.value.endswith("."):
                    if node.value != ast.get_docstring(function):
                        yield node.value


def _all_texts() -> Iterator[str]:
    configs = [("app", AppConfig), *_plugin_configs()]
    for name, config in configs:
        yield name.replace("_", " ")  # tab label
        schema = _schema(config)
        for section in schema["properties"]:
            yield section.replace("_", " ")  # drawer label
        yield from _child_texts(schema)

    # the schema only offers the camera backends of the running platform, translate all of them
    unions = (cameras.BackendsBase, cameras.BackendsLinux, cameras.BackendsWindows, cameras.BackendsDarwin)
    for backend in [model for union in unions for model in (get_args(union) or (union,))]:
        yield from _variant_texts(_schema(cast("type[BaseModel]", backend)))

    yield from _save_messages()


def collect_texts() -> dict[str, str]:
    return {text: text for text in sorted(set(_all_texts())) if text}


def main():
    OUTPUT.write_text(json.dumps(collect_texts(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUTPUT}")


if __name__ == "__main__":
    main()
