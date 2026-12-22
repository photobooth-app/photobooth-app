"""Abort running rclone jobs without leaving incomplete files on the remote.

If rclone is just terminated during a transfer, incomplete files remain on the remote. Stopping the job first gives rclone the chance to
clean up. Uses rc endpoints that are not wrapped by rclone-bin-api.
"""

import logging
import time
from collections.abc import Iterable

from rclone_api.api import RcloneApi

logger = logging.getLogger(__name__)


def stop_jobs(rclone: RcloneApi, job_ids: Iterable[int], timeout: float = 4.0) -> None:
    """Stop the jobs and wait until rclone finished cleaning up. Never raises."""
    job_ids = list(job_ids)

    for job_id in job_ids:
        try:
            rclone._post("job/stop", {"jobid": job_id}, timeout=2)
        except Exception as exc:
            logger.debug(f"could not stop rclone job {job_id}, probably finished already: {exc}")

    deadline = time.monotonic() + timeout
    for job_id in job_ids:
        try:
            while not rclone.job_status(job_id).finished:
                if time.monotonic() > deadline:
                    logger.warning(f"rclone job {job_id} did not stop within {timeout}s, incomplete files might remain on the remote")
                    return
                time.sleep(0.05)
        except Exception as exc:
            logger.debug(f"could not get status of rclone job {job_id}: {exc}")


def remove_incomplete_file(rclone: RcloneApi, fs: str, remote: str, expected_size: int) -> None:
    """Remove the file after its transfer was aborted, if it is incomplete. Never raises.

    Only needed for webdav: rclone uploads directly to the final name and does not remove the file if the job is stopped.
    Other backends use a temporary name or make the file visible after the upload is completed only.
    """
    try:
        if not str(rclone._post("operations/fsinfo", {"fs": fs}, timeout=2)["String"]).startswith("webdav"):
            return

        item = rclone._post("operations/stat", {"fs": fs, "remote": remote}, timeout=2)["item"]
        if item and item["Size"] != expected_size:
            logger.info(f"removing incomplete file {remote} from {fs}")
            rclone._post("operations/deletefile", {"fs": fs, "remote": remote}, timeout=5)
    except Exception as exc:
        logger.warning(f"could not check for incomplete file {remote} on {fs}: {exc}")


def remove_incomplete_files_of_job(rclone: RcloneApi, job_id: int, fs: str) -> None:
    """Remove incomplete files a stopped sync/copy job to fs left behind. Never raises."""
    try:
        transferred = rclone._post("core/transferred", {"group": f"job/{job_id}"}, timeout=2).get("transferred") or []
    except Exception as exc:
        logger.warning(f"could not get aborted transfers of rclone job {job_id}: {exc}")
        return

    for transfer in transferred:
        if transfer.get("error"):
            remove_incomplete_file(rclone, fs, transfer["name"], transfer["size"])
