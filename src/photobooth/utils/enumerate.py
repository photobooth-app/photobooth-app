import logging
from pathlib import Path
from threading import Lock

import serial.tools.list_ports
from rclone_api.api import RcloneApi

logger = logging.getLogger(__name__)

enumerate_lock = Lock()  # only one enumeration at the same time to avoid HW access issues


def serial_ports() -> list[str]:
    with enumerate_lock:
        ports = serial.tools.list_ports.comports()
        logger.info(f"found serial ports: {[f'{port.device}: {port.description}' for port in ports]}")
        pyserial_ports = [port.device for port in sorted(ports)]

        # if avail on linux, add also by-id paths to the list for convenience.
        serial_byid_paths = []
        try:
            serial_byid_paths = [str(path) for path in sorted(Path("/dev/serial/by-id/").glob("*"))]
            logger.info(f"found serial by-id ports: {serial_byid_paths}")
        except Exception:
            # if the list cmd errors, we ignore it
            pass

        return serial_byid_paths + pyserial_ports


def rclone_remotes() -> list[str]:
    with enumerate_lock:
        rclone_api = RcloneApi(bind="localhost:5574", config_file=Path("./config/rclone.conf"))
        rclone_api.start()
        try:
            remotes = rclone_api.config_listremotes().remotes
        finally:
            rclone_api.stop()
        logger.info(f"got remotes: {remotes}")

        return remotes
