import asyncio
import logging
import signal
from unittest.mock import patch

import pytest

logger = logging.getLogger(name=None)


def test_app():
    import photobooth.application

    photobooth.application._create_app()


def test_lifespan_signal_handlers_dispatch_per_signal_and_restore():
    import photobooth.application as app_module

    orig_sigint = signal.getsignal(signal.SIGINT)
    orig_sigterm = signal.getsignal(signal.SIGTERM)
    received: list[tuple[str, int]] = []

    def fake_sigint(signum, _frame):
        received.append(("sigint", signum))

    def fake_sigterm(signum, _frame):
        received.append(("sigterm", signum))

    signal.signal(signal.SIGINT, fake_sigint)
    signal.signal(signal.SIGTERM, fake_sigterm)

    async def _exercise():
        with (
            patch.object(app_module.sse_service, "request_shutdown") as mock_sse_stop,
            patch.object(app_module.container, "stop") as mock_container_stop,
        ):
            async with app_module.lifespan(app_module.app):
                installed_sigterm = signal.getsignal(signal.SIGTERM)
                installed_sigint = signal.getsignal(signal.SIGINT)
                assert callable(installed_sigterm)
                assert callable(installed_sigint)

                installed_sigterm(signal.SIGTERM, None)
                assert received == [("sigterm", signal.SIGTERM)]
                mock_sse_stop.assert_called_once()
                mock_container_stop.assert_called_once()

                # Second signal forwards to SIGINT handler without re-entering container.stop()
                installed_sigint(signal.SIGINT, None)
                assert received == [("sigterm", signal.SIGTERM), ("sigint", signal.SIGINT)]
                mock_sse_stop.assert_called_once()
                mock_container_stop.assert_called_once()

        assert signal.getsignal(signal.SIGINT) is fake_sigint
        assert signal.getsignal(signal.SIGTERM) is fake_sigterm

    try:
        asyncio.run(_exercise())
    finally:
        signal.signal(signal.SIGINT, orig_sigint)
        signal.signal(signal.SIGTERM, orig_sigterm)


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="SIGHUP not available on this platform")
def test_lifespan_sighup_stops_services_once():
    """closing the terminal sends SIGHUP, maybe multiple times. The services need to be stopped to not leave subprocesses running."""
    import photobooth.application as app_module

    orig_sighup = signal.getsignal(signal.SIGHUP)
    received: list[int] = []

    def fake_sighup(signum, _frame):
        received.append(signum)

    def repeated_sighup(*_):
        # another SIGHUP interrupting the handler must not be forwarded before the services are stopped
        signal.raise_signal(signal.SIGHUP)
        assert received == []

    async def _exercise():
        with (
            patch.object(app_module.sse_service, "request_shutdown"),
            patch.object(app_module.container, "stop", side_effect=repeated_sighup) as mock_container_stop,
        ):
            async with app_module.lifespan(app_module.app):
                # the first statement in the handler is logging, so this is the earliest point to be interrupted
                with patch.object(app_module.logger, "debug", side_effect=repeated_sighup):
                    signal.raise_signal(signal.SIGHUP)

                mock_container_stop.assert_called_once()
                assert received == [signal.SIGHUP]

        assert signal.getsignal(signal.SIGHUP) is fake_sighup

    signal.signal(signal.SIGHUP, fake_sighup)
    try:
        asyncio.run(_exercise())
    finally:
        signal.signal(signal.SIGHUP, orig_sighup)


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="SIGHUP not available on this platform")
def test_lifespan_respects_ignored_sighup():
    """if started using nohup, the app shall continue to run after closing the terminal"""
    import photobooth.application as app_module

    async def _exercise():
        async with app_module.lifespan(app_module.app):
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_IGN

    orig_sighup = signal.signal(signal.SIGHUP, signal.SIG_IGN)
    try:
        asyncio.run(_exercise())
    finally:
        signal.signal(signal.SIGHUP, orig_sighup)
