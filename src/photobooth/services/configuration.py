import logging
from typing import Any

from ..appconfig import appconfig
from .base import BaseService
from .config.baseconfig import BaseConfig
from .pluginmanager import PluginManagerService
from .sse import sse_service
from .sse.sse_ import SseEventConfigChanged

logger = logging.getLogger(__name__)


class ConfigurationService(BaseService):
    def __init__(self, pluginmanager_service: PluginManagerService):
        super().__init__()

        self._pms = pluginmanager_service

    def start(self):
        super().start()

        super().started()

    def stop(self):
        super().stop()

        super().stopped()

    def save(self, configurable: str):
        appconfig_or_plugin_config = self._get_appconfig_or_pluginconfig(configurable)
        appconfig_or_plugin_config.persist()

    def reset(self, configurable: str):
        appconfig_or_plugin_config = self._get_appconfig_or_pluginconfig(configurable)
        appconfig_or_plugin_config.deleteconfig()
        appconfig_or_plugin_config.__init__()  # reload in place (defaults because config is deleted)
        self._notify_clients(configurable)

    def list_configurables(self) -> list[str]:
        configurable_elements = ["app"] + self._pms.list_configurable_plugins()
        return configurable_elements

    def get_schema(self, configurable: str, language: str | None = None):
        appconfig_or_plugin_config = self._get_appconfig_or_pluginconfig(configurable)
        return appconfig_or_plugin_config.get_schema(language)

    def get_labels(self, language: str | None = None) -> dict[str, str]:
        """Names of the configurables for the navigation, those without a label are left out."""
        schemas = {name: self.get_schema(name, language) for name in self.list_configurables()}
        return {name: label for name, schema in schemas.items() if (label := schema.get("ui_schema_extra", {}).get("label"))}

    def get_current(self, configurable: str, secrets_is_allowed: bool = False) -> dict[str, Any]:
        appconfig_or_plugin_config = self._get_appconfig_or_pluginconfig(configurable)
        return appconfig_or_plugin_config.get_current(secrets_is_allowed=secrets_is_allowed)

    def validate_and_set_current_and_persist(self, configurable: str, updated_config: dict[str, Any]):
        appconfig_or_plugin_config = self._get_appconfig_or_pluginconfig(configurable)

        # On first use there is no file source to supply omitted factory bindings.
        triggers = updated_config.get("triggers")
        if configurable == "app" and isinstance(triggers, dict):
            updated_config = {**updated_config, "triggers": {**appconfig.triggers.model_dump(mode="json"), **triggers}}

        # Keep the active signing secret when a partial app patch omits misc.secret.
        if configurable == "app":
            misc = updated_config.get("misc")
            if misc is None:
                updated_config = {**updated_config, "misc": {"secret": appconfig.misc.secret.get_secret_value()}}
            elif isinstance(misc, dict) and "secret" not in misc:
                updated_config = {**updated_config, "misc": {**misc, "secret": appconfig.misc.secret.get_secret_value()}}

        # validate posted config and persist
        updated_config_validated = appconfig_or_plugin_config.model_validate(updated_config)
        updated_config_validated.validate_for_save()
        updated_config_validated.persist()

        # reload in-place https://docs.pydantic.dev/latest/concepts/pydantic_settings/#in-place-reloading
        appconfig_or_plugin_config.__init__()
        self._notify_clients(configurable)

    def _notify_clients(self, configurable: str):
        # clients use the public part of the app config only, plugin configs do not concern them.
        if configurable == "app":
            sse_service.dispatch_event(SseEventConfigChanged())

    def _get_appconfig_or_pluginconfig(self, configurable: str) -> BaseConfig:
        if not configurable:
            raise ValueError("no configurable given, cannot get config.")

        if configurable == "app":  # None or "" evals to False
            return appconfig
        else:
            plugin = self._pms.get_plugin(configurable)

            if not self._pms.is_configurable_plugin(plugin):
                raise RuntimeError(f"plugin {configurable} has no configuration!")

            return self._pms.get_plugin_configuration(plugin)
