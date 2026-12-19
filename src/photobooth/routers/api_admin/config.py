import logging
from typing import Any

from fastapi import APIRouter
from fastapi.exceptions import RequestValidationError
from pydantic_core import ValidationError

from ...container import container
from ...services.config.action_ids import ACTION_SOURCES

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/config", tags=["admin", "config"])


@router.get("/list")
def api_get_configurables():
    return container.config_service.list_configurables()


@router.delete("")
def api_reset_all_config():
    raise NotImplementedError


@router.delete("/{configurable}")
def api_reset_config(configurable: str):
    container.config_service.reset(configurable)


@router.get("/{configurable}/schema")
def api_get_config_schema(configurable: str):
    return container.config_service.get_schema(configurable)


@router.get("/{configurable}")
def api_get_config_current_active(configurable: str):
    return container.config_service.get_current(configurable, True)


@router.patch("/{configurable}")
def api_post_config_current(configurable: str, updated_config: dict[str, Any], reload: bool = False):
    """Update the configuration for appconfig (configurable=app) or a plugin (example configurable="photobooth.plugins.gpio_lights")
    The configuration is persisted also after update.
    updated_config is a generic type valid to receive json objects instead of a pydantic model because depending on the configurable
    the model is different.

    Args:
        configurable (str): app for appconfig, otherwise str with plugin name to update the config for. Defaults to None.
        updated_config (dict[str, Any]): valid json that is validated against appconfig or plugin config pydantic models
    """

    # Legacy indices are accepted only when loading files. A stale client must
    # never silently overwrite an ID-based assignment with positional data.
    if configurable == "app":
        if "hardwareinputoutput" in updated_config:
            raise RequestValidationError(
                [{"type": "value_error", "loc": ("hardwareinputoutput",), "msg": "Configure keyboard and GPIO inputs in Triggers."}]
            )
        for source in ACTION_SOURCES:
            section, name = source.split(".")
            group = updated_config.get(section)
            rows = group.get(name) if isinstance(group, dict) else None
            if isinstance(rows, list):
                for i, row in enumerate(rows):
                    if isinstance(row, dict) and ("trigger" in row or "id" not in row):
                        raise RequestValidationError(
                            [{"type": "value_error", "loc": (section, name, i), "msg": "Use action IDs and configure triggers separately."}]
                        )
    cameras = updated_config.get("cameras")
    if configurable == "app" and isinstance(cameras, dict):
        if any(key.startswith("index_backend_") for key in cameras):
            raise RequestValidationError([{"type": "value_error", "loc": ("cameras",), "msg": "Use backend IDs instead of camera indices."}])
        entries = cameras.get("group_backends")
        if isinstance(entries, list):
            for index, entry in enumerate(entries):
                if isinstance(entry, dict) and "id" not in entry:
                    raise RequestValidationError(
                        [{"type": "missing", "loc": ("cameras", "group_backends", index, "id"), "msg": "Camera backend ID required."}]
                    )

    try:
        container.config_service.validate_and_set_current_and_persist(configurable, updated_config)
    except ValidationError as exc:
        raise RequestValidationError(exc.errors()) from exc

    if reload:
        logger.info("reload parameter is set, so all registered services are reloaded now. This may take some time...")
        container.reload()
