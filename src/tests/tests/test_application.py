import asyncio
import logging
import signal
from unittest.mock import patch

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
