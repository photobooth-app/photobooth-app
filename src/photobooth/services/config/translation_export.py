"""Write locales/en-US.json, the source for translating the configuration.

Run after changing titles, descriptions, labels or messages:

    uv run python -m photobooth.services.config.translation_export
"""

import importlib
import json
from collections.abc import Iterator
from copy import deepcopy
from pathlib import Path
from typing import Any, cast, get_args

from pydantic import BaseModel

from .appconfig_ import AppConfig
from .baseconfig import BaseConfig
from .groups import cameras
from .translation import LOCALES, MESSAGE_KEYS, config_prefix, translate_model, translate_schema

PLUGINS = Path(__file__).parents[2] / "plugins"
OUTPUT = LOCALES / "en-US.json"


def _plugin_configs() -> Iterator[type[BaseConfig]]:
    for path in sorted(PLUGINS.glob("*/config.py")):
        module = importlib.import_module(f"photobooth.plugins.{path.parent.name}.config")
        for value in vars(module).values():
            if isinstance(value, type) and issubclass(value, BaseConfig) and value.__module__ == module.__name__:
                yield value


def _schema(model: type[BaseModel]) -> dict[str, Any]:
    return deepcopy(model.model_json_schema())


def collect_texts() -> dict[str, str]:
    texts: dict[str, str] = {}

    def collect(key: str, english: str) -> str:
        if texts.setdefault(key, english) != english:
            raise ValueError(f"two different texts share the key {key}")
        return english

    for config in (AppConfig, *_plugin_configs()):
        translate_schema(_schema(config), config_prefix(config), collect)

    # the schema only offers the camera backends of the running platform, translate all of them
    unions = (cameras.BackendsBase, cameras.BackendsLinux, cameras.BackendsWindows, cameras.BackendsDarwin)
    for backend in cast("list[type[BaseModel]]", [model for union in unions for model in (get_args(union) or (union,))]):
        schema = _schema(backend)
        translate_model(schema, f"app.{backend.__name__}", collect, variant=True)
        for name, model in schema.get("$defs", {}).items():
            translate_model(model, f"app.{name}", collect)

    for message, key in MESSAGE_KEYS.items():
        collect(key, message)

    return dict(sorted(texts.items()))


def main():
    OUTPUT.parent.mkdir(exist_ok=True)
    OUTPUT.write_text(json.dumps(collect_texts(), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {OUTPUT}")


if __name__ == "__main__":
    main()
