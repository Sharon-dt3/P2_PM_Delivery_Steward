"""A full cycle: every job a scheduler holds, run once now, then done (DEB's "run once", ADR-018).

The jobs come from the scheduler itself, built from the same flags as a normal start, so a cycle
runs exactly what the schedule would run: nothing extra, and nothing left out or limited. The
mode decides where the output goes (the log, or Teams), as it does on a schedule.
"""

from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime

from apscheduler.job import Job
from apscheduler.schedulers.base import BaseScheduler

from pm.approval.proposals import AUTO_SEND_FAILED, FAILED

_FAILED_STATUSES = frozenset({FAILED, AUTO_SEND_FAILED})


@dataclass(frozen=True)
class JobOutcome:
    job_id: str
    ok: bool
    detail: str = ""

    def line(self) -> str:
        if self.ok:
            return f"ok      {self.job_id}" + (f"  {self.detail}" if self.detail else "")
        return f"FAILED  {self.job_id}: {self.detail}"


def run_full_cycle(scheduler: BaseScheduler, moment: datetime) -> list[JobOutcome]:
    """Run each job once, in the order the scheduler lists them. One job failing never stops the rest."""
    return [_run(job, moment) for job in scheduler.get_jobs()]


def _run(job: Job, moment: datetime) -> JobOutcome:
    kwargs = dict(job.kwargs)
    if "moment" in inspect.signature(job.func).parameters:
        kwargs["moment"] = moment
    try:
        result = job.func(*job.args, **kwargs)
    except Exception as error:  # noqa: BLE001 - report it and carry on with the other jobs
        return JobOutcome(job.id, False, f"{type(error).__name__}: {error}")
    return _judge(job.id, result)


def _judge(job_id: str, result: object) -> JobOutcome:
    """What a job returned, in plain words. A job that returns nothing, or a failed status, is a failure:
    some jobs catch their own errors and report them this way, so an exception is not the only sign."""
    if result is None:
        return JobOutcome(job_id, False, "returned no result (see the log)")
    status = getattr(result, "status", "")
    delivery = getattr(result, "delivery_status", "")
    detail = " / ".join(part for part in (status, delivery) if part)
    if status in _FAILED_STATUSES or delivery in _FAILED_STATUSES:
        return JobOutcome(job_id, False, getattr(result, "detail", "") or detail)
    return JobOutcome(job_id, True, detail)
