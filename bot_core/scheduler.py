"""Admission control: decides when a queued job may start (free slot, RAM, disk).

Jobs wait in strict FIFO order. The job at the head of the line starts only when
  1. fewer than MAX_CONCURRENT jobs are running,
  2. enough RAM is available, and
  3. enough disk is free after reserving room for what the running jobs may still write.
Tunable from .env (all optional).
"""
import asyncio
import os
import shutil
from collections import deque
from pathlib import Path

from .jobs import Job, human_size, scan_dir
from .sysinfo import _mem

MB = 1024 * 1024
MAX_CONCURRENT = int(os.getenv("MAX_CONCURRENT", "3"))
RAM_PER_JOB = int(os.getenv("RAM_PER_JOB_MB", "250")) * MB      # free RAM needed to add one more job
DISK_PER_JOB = int(os.getenv("DISK_PER_JOB_MB", "2048")) * MB   # assumed size when real size unknown
DISK_RESERVE = int(os.getenv("DISK_RESERVE_MB", "600")) * MB    # always keep this much free
POLL_SECONDS = 3

_active: dict[int, Job] = {}
_waiting: deque[int] = deque()


def active_count() -> int:
    return len(_active)


def _outstanding(job: Job) -> int:
    """Bytes this running job may still write to disk."""
    p = job.progress
    expected = int(p.total * 1.15) if (p.total and p.phase == "download") else DISK_PER_JOB
    used = scan_dir(job.dir)[0] if job.dir else 0
    return max(expected - used, 0)


def _check(job: Job, download_dir: Path) -> str | None:
    """None = may start now; otherwise a short static reason (static so the status text doesn't churn)."""
    path = download_dir if download_dir.exists() else Path(".")
    free = shutil.disk_usage(path).free

    if not _active:  # nothing running: only refuse if the disk is truly full
        if free < DISK_RESERVE:
            raise RuntimeError(
                f"Not enough free disk space ({human_size(free)} free). Free some space on the server and resend."
            )
        return None

    if len(_active) >= MAX_CONCURRENT:
        return f"all {MAX_CONCURRENT} download slots are busy"
    try:
        _, avail = _mem()
        if avail < RAM_PER_JOB:
            return "low RAM - waiting for memory to free up"
    except OSError:
        pass
    need = DISK_PER_JOB + DISK_RESERVE + sum(_outstanding(j) for j in _active.values())
    if free < need:
        return "low disk space - waiting for space to free up"
    return None


async def acquire(job: Job, download_dir: Path) -> None:
    """Wait (FIFO) until the job may run, then register it as active."""
    _waiting.append(job.id)
    try:
        while True:
            if _waiting[0] == job.id:
                reason = _check(job, download_dir)
                if reason is None:
                    _waiting.popleft()
                    _active[job.id] = job
                    job.wait_reason = ""
                    return
                job.wait_reason = reason
            else:
                job.wait_reason = "waiting in line"
            await asyncio.sleep(POLL_SECONDS)
    except BaseException:  # cancelled or refused: leave the line
        if job.id in _waiting:
            _waiting.remove(job.id)
        raise


def release(job: Job) -> None:
    _active.pop(job.id, None)
