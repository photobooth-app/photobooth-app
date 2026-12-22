import logging

import pytest
from pluggy import PluginManager

from photobooth.plugins import PluginManagementSpec, hookimpl
from photobooth.services.pluginmanager import PluginManagerService

logger = logging.getLogger(name=None)


@pytest.fixture()
def pluginmanager_service():
    # setup
    cs = PluginManagerService()

    yield cs


def test_list_plugins(pluginmanager_service: PluginManagerService):
    assert pluginmanager_service.list_plugins()


@pytest.mark.parametrize("failing", ["first", "second", "third"])
def test_failing_plugin_does_not_affect_others(pluginmanager_service: PluginManagerService, failing: str, caplog: pytest.LogCaptureFixture):
    calls: list[tuple[str, str]] = []

    class FakePlugin:
        def __init__(self, name: str):
            self.name = name

        def _call(self, action: str):
            calls.append((action, self.name))
            if self.name == failing:
                raise RuntimeError("boom")

        @hookimpl
        def start(self):
            self._call("start")

        @hookimpl
        def stop(self):
            self._call("stop")

    pm = PluginManager("photobooth-app")
    pm.add_hookspecs(PluginManagementSpec)
    for name in ("first", "second", "third"):
        pm.register(FakePlugin(name), name)
    pluginmanager_service.pm = pm

    pluginmanager_service.start()
    assert pluginmanager_service.is_running()
    pluginmanager_service.stop()

    # pluggy calls the last registered first
    assert calls == [(action, name) for action in ("start", "stop") for name in ("third", "second", "first")]
    assert f"could not start plugin '{failing}'" in caplog.text
    assert f"could not stop plugin '{failing}'" in caplog.text
