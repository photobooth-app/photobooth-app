import itertools
import logging
import random
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, PriorityQueue

from rclone_api.api import RcloneApi, RcloneProcessException

from photobooth.plugins.synchronizer.utils import get_corresponding_remote_file

from .config import RemoteConfig
from .transfers import remove_incomplete_file, stop_jobs
from .types import CopyOperation, DeleteOperation, JobResult, JobStatus, TaskCopy, TaskDelete

logger = logging.getLogger(__name__)


@dataclass
class PipelineStats:
    pending: int
    transferring: int
    finished: int
    failed: int

    @property
    def total(self) -> int:
        return self.pending + self.transferring + self.finished + self.failed


@dataclass(order=True)
class PrioritizedJob:
    priority: int
    job_id: int = field(compare=False)
    operation: CopyOperation | DeleteOperation = field(compare=False)
    remote_subdir: str = field(default="", compare=False)

    def __str__(self):
        return f"{self.operation} @prio {self.priority:>2}"


class ThreadedImmediateSyncPipeline:
    HISTORY_LIMIT = 100

    def __init__(self, rclone: RcloneApi, remotes: list[RemoteConfig], max_concurrency: int = 2, max_retries: int = 3, retry_delay: float = 5.0):
        self.rclone = rclone
        self.remotes = remotes
        self.max_retries = max_retries
        self.retry_delay = retry_delay

        self.queue: PriorityQueue[PrioritizedJob] = PriorityQueue()

        self.results: dict[int, JobResult] = {}
        self._completed: deque[int] = deque()
        self._finished = 0
        self._failed = 0
        self._job_counter = itertools.count()
        self._by_destination: dict[tuple[str, str], deque[PrioritizedJob]] = {}

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._workers = [threading.Thread(target=self._worker_loop, name=f"rclone-immediate-worker-{i}", daemon=True) for i in range(max_concurrency)]

        for w in self._workers:
            w.start()

    # --------------------------------------------------------
    # Lifecycle
    # --------------------------------------------------------
    def request_stop(self):
        self._stop_event.set()

    def stop(self, timeout: float | None = None):
        """Stop the workers. Running transfers are aborted by the workers."""
        self.request_stop()

        deadline = None if timeout is None else time.monotonic() + timeout
        for w in self._workers:
            w.join(None if deadline is None else max(0, deadline - time.monotonic()))

    def reset(self):
        with self._lock:
            for job_id in self._completed:
                del self.results[job_id]
            self._completed.clear()
            self._finished = self._failed = 0

    # --------------------------------------------------------
    # Stats
    # --------------------------------------------------------
    def get_stats(self) -> PipelineStats:
        with self._lock:
            return PipelineStats(
                pending=sum(1 for r in self.results.values() if r.status == JobStatus.PENDING),
                transferring=sum(1 for r in self.results.values() if r.status == JobStatus.TRANSFERRING),
                finished=self._finished,
                failed=self._failed,
            )

    # --------------------------------------------------------
    # Public API
    # --------------------------------------------------------
    def submit(self, task: TaskCopy | TaskDelete, priority: int = 10):
        for r in self.remotes:
            # translate task to rclone operation for all remotes listed here
            if isinstance(task, TaskCopy):
                # rclone separates paths by "/" only, on windows it takes a backslash as part of the filename.
                op = CopyOperation(
                    str(Path.cwd().absolute()), task.file.as_posix(), r.name, Path(r.subdir, get_corresponding_remote_file(task.file)).as_posix()
                )
            elif isinstance(task, TaskDelete) and not r.copy_only_mode:
                op = DeleteOperation(r.name, Path(r.subdir, get_corresponding_remote_file(task.file)).as_posix())
            else:
                continue

            with self._lock:
                job_id = next(self._job_counter)
                job = PrioritizedJob(priority=priority, job_id=job_id, operation=op, remote_subdir=r.subdir)
                self.results[job_id] = JobResult(JobStatus.PENDING, 0, None)

                # Only the first job per destination is runnable. A delete must not overtake an upload.
                jobs = self._by_destination.setdefault((op.dst_fs, op.dst_remote), deque())
                jobs.append(job)
                if len(jobs) == 1:
                    self.queue.put(job)

    def _copyfile(self, op: CopyOperation):
        """Copy the file, there is no time limit so also large files can be transferred. Aborted if stop is requested."""
        size = Path(op.src_fs, op.src_remote).stat().st_size
        job_id = self.rclone.copyfile_async(op.src_fs, op.src_remote, op.dst_fs, op.dst_remote).jobid
        finished = False
        poll_interval = 0.05

        try:
            while not self._stop_event.wait(poll_interval):
                status = self.rclone.job_status(job_id)
                if status.finished:
                    finished = True
                    if not status.success:
                        raise RuntimeError(f"rclone copy failed: {status.error}")
                    return

                poll_interval = min(poll_interval * 2, 0.5)

            raise InterruptedError("transfer aborted, stop requested")
        finally:
            if not finished:
                stop_jobs(self.rclone, [job_id])
                remove_incomplete_file(self.rclone, op.dst_fs, op.dst_remote, size)

    # --------------------------------------------------------
    # Worker Loop
    # --------------------------------------------------------
    def _worker_loop(self):
        while not self._stop_event.is_set():
            try:
                job = self.queue.get(timeout=0.1)
            except Empty:
                continue

            attempts = 0
            success = False
            last_error: str | None = None

            while attempts < self.max_retries and not self._stop_event.is_set():
                attempts += 1

                with self._lock:
                    self.results[job.job_id] = JobResult(JobStatus.TRANSFERRING, attempts, None)

                op = job.operation

                try:
                    try:
                        # returns a list of the remote main dir or raises 404 if the folder does not exist.
                        # checked on the worker thread so submit() never blocks callers and unmounted USB targets are skipped.
                        self.rclone.ls(op.dst_fs, job.remote_subdir)
                    except RcloneProcessException as exc:
                        logger.info(f"{op.dst_fs}{job.remote_subdir} not available, error code {exc.status}, skipping.")
                        last_error = f"remote not available (status {exc.status})"
                        break

                    if isinstance(op, CopyOperation):
                        self._copyfile(op)
                    elif isinstance(op, DeleteOperation):
                        self.rclone.deletefile(op.dst_fs, op.dst_remote)
                    else:
                        raise RuntimeError(f"Unsupported operation type: {type(op)!r}")

                    logger.debug(f"immediate sync finished: {job}")

                    success = True
                    break  # <-- job finished successfully, quit retry loop

                except Exception as exc:
                    last_error = str(exc)
                    if not self._stop_event.is_set():
                        logger.warning(f"immediate sync attempt {attempts}/{self.max_retries} failed: {job}: {exc}")

                    with self._lock:
                        self.results[job.job_id] = JobResult(JobStatus.TRANSFERRING, attempts, last_error)

                    self._stop_event.wait(self.retry_delay + random.uniform(0, 0.5))

            with self._lock:
                if success:
                    self._finished += 1
                    self.results[job.job_id] = JobResult(JobStatus.FINISHED, attempts, None)
                else:
                    self._failed += 1
                    self.results[job.job_id] = JobResult(JobStatus.FAILED, attempts, last_error or "max retries exceeded")

                # Evict in completion order so a slow transfer never loses its state.
                self._completed.append(job.job_id)
                if len(self._completed) > self.HISTORY_LIMIT:
                    del self.results[self._completed.popleft()]

                destination = (job.operation.dst_fs, job.operation.dst_remote)
                jobs = self._by_destination[destination]
                jobs.popleft()
                if jobs:
                    self.queue.put(jobs[0])
                else:
                    del self._by_destination[destination]
