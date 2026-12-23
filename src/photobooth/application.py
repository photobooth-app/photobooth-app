"""Application module."""

import logging
import signal
import threading
from contextlib import asynccontextmanager
from importlib.metadata import version
from pathlib import Path
from types import FrameType
from typing import Any

from fastapi import FastAPI
from fastapi.exception_handlers import http_exception_handler, request_validation_exception_handler
from fastapi.exceptions import HTTPException, RequestValidationError
from fastapi.requests import Request
from fastapi.staticfiles import StaticFiles
from starlette.routing import Route

from .container import container
from .routers import api, api_admin
from .routers.mcp_server import mcp_endpoint, mcp_upload_router
from .routers.media import media_router
from .routers.static import static_router
from .routers.userdata import userdata_router
from .services.sse import sse_service

logger = logging.getLogger(f"{__name__}")


@asynccontextmanager
async def lifespan(_: FastAPI):
    # workaround to free resources on shutdown and prevent stalling
    # https://github.com/encode/uvicorn/issues/1579#issuecomment-1419635974

    # start app
    previous_handlers: dict[signal.Signals, Any] = {}
    shutdown_requested = False

    def terminate_now(signum: int, frame: FrameType | None = None):
        nonlocal shutdown_requested

        if not shutdown_requested:
            shutdown_requested = True
            logger.debug(f"shutting down app via signal handler ({signum})")
            sse_service.request_shutdown()
            container.stop()
        elif signal.Signals(signum).name == "SIGHUP":
            # closing a terminal sends SIGHUP multiple times at once and interrupts this handler.
            # Do not forward repeated ones, because that kills the app before the services are stopped.
            return

        previous_handler = previous_handlers.get(signal.Signals(signum))
        if callable(previous_handler):
            previous_handler(signum, frame)
        elif previous_handler == signal.SIG_DFL:
            signal.signal(signum, signal.SIG_DFL)
            signal.raise_signal(signum)

    if threading.current_thread() is not threading.main_thread():
        # https://github.com/encode/uvicorn/pull/871
        # Signals can only be listened to from the main thread.
        # usually only during testing, but no need in testing for this.
        logger.debug("lifecycle hook not installing signal, because current_thread not main_thread")
    else:
        logger.debug("lifecycle hook installing signal to handle app shutdown")
        handle_signals = [signal.SIGINT, signal.SIGTERM]
        # SIGHUP is sent if the terminal running the app is closed (not avail on Windows). Without handling it, the app is
        # killed without stopping the services and subprocesses like rclone are left running.
        # If it is ignored already, the app was started using nohup and shall survive closing the terminal.
        if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) != signal.SIG_IGN:
            handle_signals.append(signal.SIGHUP)

        for sig in handle_signals:
            previous_handlers[sig] = signal.getsignal(sig)
            signal.signal(sig, terminate_now)

    # deliver app
    try:
        async with mcp_endpoint.run():
            yield
    finally:
        # Clean up: restore original signal handlers
        for sig, previous_handler in previous_handlers.items():
            if previous_handler is not None:
                signal.signal(sig, previous_handler)


def _create_app() -> FastAPI:
    _app = FastAPI(
        title="Photobooth-App API",
        description="API may change any time.",
        version=version("photobooth-app"),
        contact={
            "name": "mgineer85",
            "url": "https://github.com/photobooth-app/photobooth-app",
            "email": "me@mgineer85.de",
        },
        license_info={
            "name": "MIT",
            "url": "https://github.com/photobooth-app/photobooth-app/blob/main/LICENSE.md",
        },
        docs_url="/api/doc",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        dependencies=[],
        lifespan=lifespan,
    )
    _app.include_router(api.router)
    _app.include_router(api_admin.router)
    _app.include_router(media_router)
    _app.include_router(static_router)
    _app.include_router(userdata_router)
    _app.include_router(mcp_upload_router)
    _app.router.routes.append(Route("/mcp", endpoint=mcp_endpoint))  # a mount would redirect to /mcp/, that is caught by the spa below

    # also for convenience serve the share file so when a local hotspot is open it works just out of the box.
    _app.mount(
        "/sharepage/", StaticFiles(directory=Path(__file__).parent.parent.resolve().joinpath("web/sharepage"), html=True), name="web_sharepage"
    )
    # serve the spa # this is last so it catches all if not found a match earlier.
    _app.mount("/", StaticFiles(directory=Path(__file__).parent.parent.resolve().joinpath("web/frontend"), html=True), name="web_spa")

    async def custom_http_exception_handler(request: Request, exc):
        logger.error(f"HTTPException: {request.url=} {exc=}")
        return await http_exception_handler(request, exc)

    async def validation_exception_handler(request: Request, exc):
        logger.error(f"RequestValidationError: {request.url=} {exc=}")
        return await request_validation_exception_handler(request, exc)

    _app.add_exception_handler(HTTPException, custom_http_exception_handler)
    _app.add_exception_handler(RequestValidationError, validation_exception_handler)

    return _app


app = _create_app()
