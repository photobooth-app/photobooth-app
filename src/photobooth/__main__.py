#!/usr/bin/python3
"""
Photobooth Application start script
"""

import argparse
import logging
import sys
from importlib.metadata import version
from pathlib import Path

import uvicorn

from .application import app
from .container import container
from .database.database import create_db_and_tables

parser = argparse.ArgumentParser()
parser.add_argument("--host", action="store", type=str, default="0.0.0.0", help="Host the server is bound to (default: %(default)s).")
parser.add_argument("--port", action="store", type=int, default=8000, help="Port the server listens to (default: %(default)s).")

logger = logging.getLogger(f"{__name__}")


def main(args=None, run_server: bool = True):
    args = parser.parse_args(args)  # parse here, not above because pytest system exit 2
    logger.info(f"✨ Welcome to the photobooth-app v{version('photobooth-app')} ✨")

    logger.info("Booting app, this can take some time depending on installed extras...")

    # create all db before anything else...
    create_db_and_tables()

    host = args.host
    port = args.port

    logger.info(f"photobooth directory: {Path(__file__).parent.resolve()}")
    logger.info(f"working directory: {Path.cwd().resolve()}")

    # Preview frames are already JPEGs. Avoid compressing them again for each WebSocket client.
    server = uvicorn.Server(uvicorn.Config(app=app, host=host, port=port, log_level="info", workers=None, ws_per_message_deflate=False))

    # adjust logging after uvicorn setup
    container.logging_service.uvicorn()

    # serve, loops endless
    # this one is not executed in tests because it's not stoppable from within
    if run_server:
        try:
            # start all services
            container.start()
            server.run()
        except KeyboardInterrupt:
            logger.info("got ctrl-c, photobooth-app stopped")


if __name__ == "__main__":
    main(args=sys.argv[1:])  # for testing
    sys.exit(None)
