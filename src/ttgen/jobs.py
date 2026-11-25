"""Generating timetables in the background.

A search runs for up to several minutes.  Held open as one HTTP request it
would be cut off by any proxy with a 60-second timeout while the server kept
on searching, so instead a request *starts* a job and the page asks how it is
going.  A fixed number of searches run at once (each uses many cores and, for
a big department, gigabytes of memory); the rest wait in line, and only a full
line is refused.

Jobs live in this process's memory -- the result they produce is saved as a
draft in the database, so a restart loses a search in progress, never a
finished timetable.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

_log = logging.getLogger("ttgen.jobs")

# How long a finished job's answer is kept for the page to collect.
KEEP_SECONDS = 3600


class QueueFull(RuntimeError):
    pass


@dataclass
class Job:
    id: str
    user_id: int | None
    department: str
    time_limit: float
    created: float = field(default_factory=time.monotonic)
    state: str = "queued"          # queued | running | done | failed | cancelled
    started: float | None = None
    finished: float | None = None
    result: dict[str, Any] | None = None
    error: str | None = None
    stop: threading.Event = field(default_factory=threading.Event)

    def view(self, position: int | None = None) -> dict[str, Any]:
        now = time.monotonic()
        out: dict[str, Any] = {
            "job": self.id,
            "state": self.state,
            "time_limit": self.time_limit,
            "elapsed": round(((self.finished or now) - self.started), 1) if self.started else 0,
            "stopping": self.stop.is_set() and self.state in ("queued", "running"),
        }
        if position is not None:
            out["position"] = position
        if self.state == "done":
            out["result"] = self.result
        if self.state == "failed":
            out["detail"] = self.error
        return out


class Queue:
    def __init__(self, workers: int, capacity: int):
        self.workers = workers
        self.capacity = capacity        # waiting jobs allowed beyond the running ones
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="solve")
        self._jobs: dict[str, Job] = {}
        self._order: list[str] = []     # submission order, for queue positions
        self._lock = threading.Lock()

    def _prune(self) -> None:
        now = time.monotonic()
        for jid in list(self._jobs):
            job = self._jobs[jid]
            if job.finished and now - job.finished > KEEP_SECONDS:
                del self._jobs[jid]
        self._order = [j for j in self._order if j in self._jobs]

    def active(self) -> int:
        return sum(1 for j in self._jobs.values() if j.state in ("queued", "running"))

    def submit(self, work: Callable[[threading.Event], dict[str, Any]], *,
               user_id: int | None, department: str, time_limit: float) -> Job:
        with self._lock:
            self._prune()
            if self.active() >= self.workers + self.capacity:
                raise QueueFull("too many timetables are being generated right now -- "
                                "try again in a few minutes")
            job = Job(uuid.uuid4().hex[:12], user_id, department, time_limit)
            self._jobs[job.id] = job
            self._order.append(job.id)
            waiting = self.active()
        _log.info("job %s queued: dept=%s limit=%ss (%d active)", job.id, department or "-",
                  int(time_limit), waiting)
        self._pool.submit(self._run, job, work)
        return job

    def _run(self, job: Job, work: Callable[[threading.Event], dict[str, Any]]) -> None:
        if job.stop.is_set():                 # cancelled while waiting
            job.state, job.finished = "cancelled", time.monotonic()
            return
        job.state, job.started = "running", time.monotonic()
        try:
            job.result = work(job.stop)
            job.state = "done"
        except Exception as exc:              # reported to the page, not raised
            detail = getattr(exc, "detail", None)
            job.error = str(detail or exc) or exc.__class__.__name__
            job.state = "failed"
        finally:
            job.finished = time.monotonic()
            status = (job.result or {}).get("status") or job.error or ""
            _log.info("job %s %s after %.1fs %s", job.id, job.state,
                      job.finished - (job.started or job.finished), status)

    def get(self, job_id: str) -> Job | None:
        return self._jobs.get(job_id)

    def position(self, job: Job) -> int | None:
        """1 = next to start; None once it has started."""
        if job.state != "queued":
            return None
        waiting = [j for j in self._order if self._jobs.get(j) and self._jobs[j].state == "queued"]
        return waiting.index(job.id) + 1 if job.id in waiting else None

    def cancel(self, job: Job) -> None:
        job.stop.set()
