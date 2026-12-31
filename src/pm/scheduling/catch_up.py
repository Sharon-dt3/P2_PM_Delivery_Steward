"""P2's catch-up on startup: the jobs that were due while the scheduler was stopped are made up when it starts (see spine.scheduling.catchup for the mechanism).

What P2 decides, because it is the only part that knows what its jobs do:

  what counts as done   A morning brief that was generated, an end-of-day summary that was summarised, a channel brief that was proposed from P1's record, a weekly
                        report that was made. A job that returned having had nothing to work from (an evening brief before P1 wrote its record, an end-of-day summary
                        whose model failed, a weekly report that could not be made) is not done: it is tried again at the next start.
  how a late run posts     Like one on time: no run waits for a person because it is late (decided 30 Dec 2026). It is approved under the same rules as any other,
                        and it says the day it was made for.
  how far back          PM_CATCH_UP_HOURS (default 72, so a stop on Friday afternoon is made up on Monday morning); 0 turns catch-up off. Only the latest missed run of
                        each job is made up.
  while it runs         every PM_CATCH_UP_TICK_MINUTES (default 10; 0 off) a running scheduler looks again and makes up what it was not awake to run: the machine slept through
                        a fire time and woke with this process still alive, so there is no start to make it up at. The same rules apply; a fire time is tried at most three times and never while a run of it is under way.

The ledger is a table in the same database the jobs write to, so a scratch database (--db /tmp/x.db) is a scratch ledger.
"""

from __future__ import annotations

import inspect
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from spine.scheduling.catchup import DEFAULT_GRACE, CatchUp, CatchUpItem, RunLedger

from pm.approval import service
from pm.approval.proposals import FAILED_DELIVERY
from pm.jobs import (
    channel_brief_job,
    end_of_day_job,
    morning_brief_job,
    risk_agent_job,
    risk_gap_job,
    tracker_delta_job,
)
from pm.scheduling import weekly_report as weekly

logger = logging.getLogger(__name__)

ENV_HOURS = "PM_CATCH_UP_HOURS"
DEFAULT_HOURS = 72
ENV_TICK_MINUTES = "PM_CATCH_UP_TICK_MINUTES"
DEFAULT_TICK_MINUTES = 10
TICK_JOB_ID = "catch_up_tick"

_DONE_STATUSES = {
    "pm:morning_brief:": {morning_brief_job.GENERATED, morning_brief_job.SKIPPED_NON_WORKING_DAY},
    "pm:end_of_day:": {end_of_day_job.SUMMARISED, end_of_day_job.SKIPPED_NON_WORKING_DAY},
    "pm:channel_": {channel_brief_job.PROPOSED_FROM_RECORD, channel_brief_job.SKIPPED_NON_WORKING_DAY},
    "pm:risk_gaps": {risk_gap_job.PROPOSED, risk_gap_job.NOTHING_NEW, risk_gap_job.SKIPPED_NON_WORKING_DAY},  # a run that found nothing new is a finished run
    "pm:tracker_delta:": {tracker_delta_job.SUMMARISED, tracker_delta_job.SKIPPED_QUIET, tracker_delta_job.SKIPPED_NON_WORKING_DAY},  # a quiet day is a finished run
}


def lookback() -> timedelta | None:
    """How far back a missed run is made up, from PM_CATCH_UP_HOURS; None when it is 0 (off). A value that cannot be read is an error that says what is wrong."""
    raw = (os.environ.get(ENV_HOURS) or str(DEFAULT_HOURS)).strip()
    try:
        hours = float(raw)
    except ValueError:
        raise ValueError(f"{ENV_HOURS} must be a number of hours (0 turns catch-up off); got {raw!r}") from None
    if hours < 0:
        raise ValueError(f"{ENV_HOURS} must not be negative; got {raw!r}")
    return timedelta(hours=hours) if hours else None


def tick_interval() -> timedelta | None:
    """How often a running scheduler looks for a missed run, from PM_CATCH_UP_TICK_MINUTES; None when it is 0 (off). A value that cannot be read is an error that says what is wrong."""
    raw = (os.environ.get(ENV_TICK_MINUTES) or str(DEFAULT_TICK_MINUTES)).strip()
    try:
        minutes = float(raw)
    except ValueError:
        raise ValueError(f"{ENV_TICK_MINUTES} must be a number of minutes (0 turns the look while running off); got {raw!r}") from None
    if minutes < 0:
        raise ValueError(f"{ENV_TICK_MINUTES} must not be negative; got {raw!r}")
    return timedelta(minutes=minutes) if minutes else None


UNSENT = "a message did not go to Teams; if the approvals page lists it, send it again there"


def unsent(result: object) -> bool:
    """Whether a message the job made did not go, for a job with one message or one per channel."""
    deliveries = [getattr(result, "delivery_status", None), *(post.status for post in getattr(result, "posts", ()))]
    return any(delivery in FAILED_DELIVERY for delivery in deliveries)


def why_not_done(job_id: str, result: object) -> str:
    """What to record for a run that is not done, when the job can say more than its status. "" when it cannot."""
    return UNSENT if unsent(result) else getattr(result, "not_done_reason", "")


def succeeded(job_id: str, result: object) -> bool:
    """Whether a job's return value says it did its work. A message that did not go is work not done."""
    if unsent(result):
        return False
    if job_id == weekly.JOB_ID:
        return result is not None
    for prefix, statuses in _DONE_STATUSES.items():
        if job_id.startswith(prefix):
            return getattr(result, "status", None) in statuses
    return True


def hold(func) -> dict | None:
    """What a late run is called with besides its moment: nothing, so it posts under the same rules as a run on time. None for a job that takes no
    policy and is not one of the risk checks (which post nothing), which is therefore not made up when late."""
    if func in (risk_gap_job.run_risk_gap_job, risk_agent_job.run_risk_agent_job) or "policy" in inspect.signature(func).parameters:
        return {}
    return None


@dataclass
class CatchUpReport:
    enabled: bool
    armed_at: datetime | None = None
    just_armed: bool = False  # this start is the one that began the ledger: nothing earlier can be vouched for
    items: list[CatchUpItem] = field(default_factory=list)
    tick: timedelta | None = None  # how often a running scheduler looks again for a missed run; None when it does not


_FROM_ENVIRONMENT = object()


def enable(
    scheduler, db_path: str | Path, *, now: datetime | None = None, window: timedelta | None | object = _FROM_ENVIRONMENT,
    tick: timedelta | None | object = _FROM_ENVIRONMENT,
) -> CatchUpReport:
    """Record every run that finishes, queue the runs that were missed, and (unless `tick` is off) add the timer by which a running scheduler makes up what it slept
    through. Call once, after every job is added and before the scheduler starts."""
    window = lookback() if window is _FROM_ENVIRONMENT else window
    tick = tick_interval() if tick is _FROM_ENVIRONMENT else tick
    if window is None:
        return CatchUpReport(enabled=False)
    now = now or datetime.now(timezone.utc)
    existed = _has_ledger(db_path)
    ledger = RunLedger(db_path, now=now)
    catch_up = CatchUp(scheduler, ledger, lookback=window, grace=DEFAULT_GRACE, succeeded=succeeded, hold=hold, why_not=why_not_done)
    catch_up.listen()
    items = catch_up.plan(now)
    catch_up.schedule(items)
    for item in items:
        logger.warning("catch_up job=%s scheduled_for=%s late=%s", item.job_id, item.scheduled_for.isoformat(), item.late)
    if tick is not None:
        scheduler.add_job(
            _look, "interval", args=(catch_up, db_path), seconds=tick.total_seconds(), id=TICK_JOB_ID, coalesce=True, max_instances=1,
            misfire_grace_time=6 * 3600,  # after a sleep it looks at once, not at the next interval
        )
    return CatchUpReport(enabled=True, armed_at=ledger.armed_at, just_armed=not existed, items=items, tick=tick)


def _look(catch_up: CatchUp, db_path: str | Path) -> None:
    """One look while running: make up what was slept through, and send what the kill switch held now that it is released."""
    catch_up.run_missed()
    for sent in service.send_held(db_path=db_path):
        logger.warning("held_by_kill_switch_released proposal=%s outcome=%s", sent.proposal_id, sent.outcome)


def ledger_for(db_path: str | Path, *, now: datetime | None = None) -> RunLedger | None:
    """The ledger a restart's catch-up reads, for a run made some other way (a full cycle) to be written into, so that restart does not make it up
    again. None when catch-up is off (PM_CATCH_UP_HOURS=0), as `enable` does nothing then. Opening it creates it, as `enable` does."""
    if lookback() is None:
        return None
    return RunLedger(db_path, now=now or datetime.now(timezone.utc))


def _has_ledger(db_path: str | Path) -> bool:
    import sqlite3

    path = Path(db_path)
    if not path.exists():
        return False
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'scheduler_ledger'").fetchone() is not None
    finally:
        conn.close()
