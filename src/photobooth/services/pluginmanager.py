import logging
from typing import Literal, cast

from pluggy import HookCaller, PluginManager

from ..plugins import pm as pluggy_pm
from ..plugins.base_plugin import BaseConfig, BasePlugin
from .base import BaseService

logger = logging.getLogger(__name__)


class PluginManagerService(BaseService):
    def __init__(self):
        super().__init__()

        # use central singleton pluggy pluginmanager
        self.pm: PluginManager = pluggy_pm

        self.pm.hook.init()

    def start(self):
        """When the pluginmanager is started, it will start all registered plugins that have the start hook registered"""
        super().start()

        logger.info(f"registered plugins: {self.list_plugins()}")

        self._call_each_plugin("start")

        super().started()

    def stop(self):
        """When the pluginmanager is stoppped, it will stop all registered plugins that have the stop hook registered"""
        super().stop()

        self._call_each_plugin("stop")

        super().stopped()

    def _call_each_plugin(self, hook_name: Literal["start", "stop"]):
        """Call the hook separately for each plugin, because pluggy skips all remaining plugins if one raises an exception."""
        hook_caller: HookCaller = getattr(self.pm.hook, hook_name)

        for hookimpl in reversed(hook_caller.get_hookimpls()):  # same order as pluggy
            try:
                hookimpl.function()
            except Exception as exc:
                logger.critical(f"could not {hook_name} plugin '{hookimpl.plugin_name}'", exc_info=exc)

    def get_plugin(self, plugin_name: str) -> BasePlugin[BaseConfig]:
        _plugin = self.pm.get_plugin(plugin_name)

        if not _plugin:
            raise ValueError(f"there is no plugin with name '{plugin_name}'!")

        return _plugin

    def list_plugins(self) -> list[str]:
        plugins: list[str] = []

        for name, _ in self.pm.list_name_plugin():
            plugins.append(name)

        return plugins

    def exec_plugin_action(self, plugin, action):
        # get plugin in route and exec from there?
        raise NotImplementedError

    @staticmethod
    def is_configurable_plugin(plugin: BasePlugin[BaseConfig]) -> bool:
        try:
            plugin._config.get_current()
        except AttributeError:
            return False
        else:
            return True

    @staticmethod
    def get_plugin_configuration(plugin: BasePlugin[BaseConfig]) -> BaseConfig:
        return plugin._config

    def list_configurable_plugins(self) -> list[str]:
        configurable_plugins: list[str] = []

        for name, plugin in self.pm.list_name_plugin():
            if self.is_configurable_plugin(cast(BasePlugin[BaseConfig], plugin)):
                configurable_plugins.append(name)

        return configurable_plugins
