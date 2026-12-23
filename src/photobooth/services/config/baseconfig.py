"""
AppConfig class providing central config
file called appconfig_ to avoid conflicts with the singleton appconfig in __init__
"""

import logging
import os
import shutil
import tempfile
from collections.abc import Callable, Iterable
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from typing import Any, ClassVar, LiteralString, NamedTuple

import jsonref
from pydantic import BaseModel
from pydantic_core import InitErrorDetails, PydanticCustomError, ValidationError
from pydantic_settings import BaseSettings, JsonConfigSettingsSource, PydanticBaseSettingsSource, SettingsConfigDict

from .translation import config_prefix, translate_schema, translator

logger = logging.getLogger(__name__)


ConfigPath = tuple[str | int, ...]


class SaveIssue(NamedTuple):
    path: ConfigPath
    message: LiteralString
    # Related fields that can invalidate a previously reported error in the editor.
    depends_on: tuple[ConfigPath, ...] = ()

    def prefixed(self, *prefix: str | int) -> "SaveIssue":
        return SaveIssue(prefix + self.path, self.message, tuple(prefix + path for path in self.depends_on))


def new_item_default(item: BaseModel, *, exclude: set[str] | None = None) -> Callable[[dict[str, Any]], None]:
    """Describe Add separately from the factory configuration of the whole list."""

    def add_default(schema: dict[str, Any]) -> None:
        schema["items"]["default"] = item.model_dump(mode="json", exclude=exclude)

    return add_default


def _strip_secrets(schema: dict[str, Any], value: Any) -> bool:
    """Prune sensitive fields in place. Return True if the whole value must be omitted."""
    if schema.get("writeOnly"):
        # An empty key explicitly clears credentials when switching providers.
        return value is not None and value != ""
    if isinstance(value, dict):
        for name in list(value):
            field = schema.get("properties", {}).get(name, schema.get("additionalProperties"))
            if isinstance(field, dict) and _strip_secrets(field, value[name]):
                del value[name]
    if isinstance(value, list) and "items" in schema:
        # Removing an individual primitive would silently shift the other indices.
        if any(_strip_secrets(schema["items"], item) for item in value):
            return True
    return any(_strip_secrets(branch, value) for keyword in ("oneOf", "anyOf", "allOf") for branch in schema.get(keyword, []))


def _clean_defaults(schema: dict[str, Any]) -> None:
    """Each field or item can carry its own default, including complete nested models."""
    if "default" in schema and _strip_secrets(schema, schema["default"]):
        del schema["default"]
    for keyword in ("properties", "$defs"):
        for field in schema.get(keyword, {}).values():
            _clean_defaults(field)
    for keyword in ("items", "additionalProperties"):
        if isinstance(schema.get(keyword), dict):
            _clean_defaults(schema[keyword])
    for keyword in ("oneOf", "anyOf", "allOf"):
        for branch in schema.get(keyword, []):
            _clean_defaults(branch)


class BaseConfig(BaseSettings):
    json_source: ClassVar[type[JsonConfigSettingsSource]] = JsonConfigSettingsSource
    model_config = SettingsConfigDict(
        env_file_encoding="utf-8",
        # first in following list is least important; last .env file overwrites the other.
        env_file=[".env.installer", ".env.dev", ".env.test", ".env.prod"],
        env_nested_delimiter="__",
        case_sensitive=True,
        extra="ignore",
        json_file_encoding="utf-8",
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (init_settings, cls.json_source(settings_cls), dotenv_settings, env_settings, file_secret_settings)

    def get_schema(self, language: str | None = None):
        """Inline references for JSON Forms, retaining field metadata beside $ref."""
        schema = self.model_json_schema()
        if language:
            schema = deepcopy(schema)
            translate_schema(schema, config_prefix(type(self)), translator(language))
        schema = jsonref.replace_refs(schema, merge_props=True, proxies=False)
        _clean_defaults(schema)
        return schema

    def save_issues(self) -> Iterable[SaveIssue]:
        """Checks for the admin editor that must not prevent opening older configurations."""
        return ()

    def validate_for_save(self) -> None:
        errors = []
        for issue in self.save_issues():
            context = {"depends_on": issue.depends_on} if issue.depends_on else None
            errors.append(InitErrorDetails(type=PydanticCustomError("config_invalid", issue.message, context), loc=issue.path, input=None))
        if errors:
            raise ValidationError.from_exception_data(type(self).__name__, errors)

    def get_current(self, secrets_is_allowed: bool = False):
        return self.model_dump(context={"secrets_is_allowed": secrets_is_allowed}, mode="json")

    def reset_defaults(self):
        # reload in-place https://docs.pydantic.dev/latest/concepts/pydantic_settings/#in-place-reloading
        self.__init__()

    def persist(self):
        """Persist config to file atomically."""

        json_file_cfg = self.model_config.get("json_file")
        if not json_file_cfg:
            raise ValueError(f"{type(self).__name__} has no json_file configured.")

        json_file = Path(str(json_file_cfg))
        encoding = self.model_config.get("json_file_encoding") or "utf-8"

        # if a config exists, backup before overwriting
        self._backup_config()

        json_file.parent.mkdir(parents=True, exist_ok=True)
        payload = self.model_dump_json(context={"secrets_is_allowed": True}, indent=2)

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding=encoding,
                dir=json_file.parent,
                prefix=f".{json_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as write_file:
                tmp_path = Path(write_file.name)
                write_file.write(payload)
                write_file.flush()
                os.fsync(write_file.fileno())

            os.replace(tmp_path, json_file)
            tmp_path = None
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)

        logger.debug(f"persisted config to {json_file}")

        # remove old config to not clutter the config dir
        self._remove_old_configs()

    def deleteconfig(self):
        """Reset to defaults"""
        logger.debug("config reset to default")
        json_file = None

        try:
            json_file = str(self.model_config.get("json_file"))
            os.remove(json_file)
            logger.debug(f"deleted {json_file} file.")
        except (FileNotFoundError, PermissionError):
            logger.warning(f"delete {json_file} file failed.")

    def _backup_config(self):
        json_file = str(self.model_config.get("json_file"))
        if Path(json_file).exists():
            datetimestr = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.copy2(json_file, f"{json_file}_backup-{datetimestr}")

    def _remove_old_configs(self):
        KEEP_NO = 10
        json_file = Path(str(self.model_config.get("json_file")))
        json_file_name = json_file.name
        json_file_folder = json_file.parent
        paths = sorted(json_file_folder.glob(f"{json_file_name}_backup-*"), key=os.path.getmtime, reverse=True)

        if len(paths) > KEEP_NO:
            for path in paths[KEEP_NO:]:
                logging.debug(f"deleting old config {path}")
                os.remove(path)
