import logging
import shlex
import subprocess
from typing import Literal

from fastapi import APIRouter

from ...appconfig import appconfig
from ...container import container

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/system", tags=["system"])


@router.get("/host/{param}")
def api_cmd_host(param: Literal["reboot", "shutdown"]):
    logger.info(f"api_cmd_host param={param}")

    try:
        if param == "reboot":
            cmd = appconfig.misc.cmd_reboot
        elif param == "shutdown":
            cmd = appconfig.misc.cmd_shutdown

        args = shlex.split(cmd)
        subprocess.run(args, timeout=10, check=True)
    except Exception as exc:
        logger.error(f"could not {param}, error: {exc}")

    return "OK"


@router.get("/service/{param}")
def api_cmd_service(param: Literal["reload"]):
    logger.info(f"api_cmd_service param={param}")

    if param == "reload":
        container.reload()

    return "OK"
