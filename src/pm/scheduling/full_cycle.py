"""A full cycle: every job the scheduler would have run by now, run once, then done (DEB's "run once", ADR-018).

The jobs come from the scheduler itself, built from the same flags as a normal start, so a cycle
runs exactly what the schedule would run: nothing extra, and nothing left out. A job whose time has
not come today waits, so a cycle never makes a half-day report: the evening summary is made after its
time, as it is on a schedule, and one made earlier would take that day's place. The mode decides where
the output goes (the log, or Teams), as it does on a schedule.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from apscheduler.job import Job
from apscheduler.schedulers.base import BaseScheduler
from apscheduler.triggers.cron import CronTrigger
from spine.scheduling.catchup import RunLedger, latest_fire

from pm.approval.proposals import AUTO_SEND_FAILED, FAILED
from pm.scheduling.catch_up import succeeded

logger = logging.getLogger(__name__)

_FAILED_STATUSES = frozenset({FAILED, AUTO_SEND_FAILED})


@dataclass(frozen=True)
class JobOutcome:
    job_id: str
    ok: bool
    detail: str = ""
    due: bool = True
    """False when the job's time has not come today: it did not run, and that is not a failure."""

    def line(self) -> str:
        if not self.due:
            return f"waiting {self.job_id}: {self.detail}"
        if self.ok:
            return f"ok      {self.job_id}" + (f"  {self.detail}" if self.detail else "")
        return f"FAILED  {self.job_id}: {self.detail}"


def run_full_cycle(scheduler: BaseScheduler, moment: datetime, *, ledger: RunLedger | None = None) -> list[JobOutcome]:
    """Run each job that is due once, in the order the scheduler lists them. One job failing never stops the rest.

    With a `ledger`, each run that did its work is recorded as the scheduler would record it, so that the next start's
    catch-up does not make it up again."""
    return [_run(job, moment, ledger) for job in scheduler.get_jobs()]


def _waiting_until(job: Job, moment: datetime) -> str | None:
    """Why a job is not due: its next time today or later, in its own timezone. None when it is due, that is
    when the time it fires today has come. The trigger knows which days it fires on, so a weekly job
    waits for its day and a working-day job waits out the weekend."""
    zone = getattr(job.trigger, "timezone", None)
    if zone is None:
        return None
    midnight = moment.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    due_at = job.trigger.get_next_fire_time(None, midnight)
    if due_at is None or due_at <= moment:
        return None
    return f"not due yet, next at {due_at:%a %H:%M} {zone}"


def _run(job: Job, moment: datetime, ledger: RunLedger | None) -> JobOutcome:
    waiting = _waiting_until(job, moment)
    if waiting is not None:
        return JobOutcome(job.id, True, waiting, due=False)
    kwargs = dict(job.kwargs)
    if "moment" in inspect.signature(job.func).parameters:
        kwargs["moment"] = moment
    try:
        result = job.func(*job.args, **kwargs)
    except Exception as error:  # noqa: BLE001 - report it and carry on with the other jobs
        return JobOutcome(job.id, False, f"{type(error).__name__}: {error}")
    outcome = _judge(job.id, result)
    if outcome.ok and ledger is not None:
        _record(ledger, job, result, moment)
    return outcome


def _record(ledger: RunLedger, job: Job, result: object, moment: datetime) -> None:
    """What the scheduler's listener does when a job finishes: write down the fire time it stood for, if the job says it did its work.
    A fire time still ahead of the real clock (a cycle run `--at` a later time) is never written, or the real run would be skipped.
    A ledger that cannot be written is logged and the cycle goes on, as the listener does."""
    if not isinstance(job.trigger, CronTrigger) or not succeeded(job.id, result):
        return
    midnight = moment.astimezone(job.trigger.timezone).replace(hour=0, minute=0, second=0, microsecond=0)
    fire = latest_fire(job.trigger, moment, midnight)
    if fire is None or fire > datetime.now(timezone.utc):
        return
    try:
        ledger.record(job.id, fire)
    except Exception as error:  # noqa: BLE001
        logger.error("catch_up_record_failed job=%s error=%s: %s", job.id, type(error).__name__, error)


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
