"""Catch-up on startup: what was due while the scheduler was not running.

APScheduler keeps its schedule in memory. A job whose fire time passes while the process is stopped is not late, it is forgotten: the 6-hour misfire
grace (see scheduler.add_scheduled_jobs) only covers a process that was running but delayed. So a runner stopped on Friday afternoon and started on Saturday
has silently skipped Friday. This module makes that visible and fixes it, for any cron job on any APScheduler scheduler.

  RunLedger   which scheduled runs finished, by job id and by the instant they were scheduled for. A small SQLite table; created on first use. Beside it, for the
              process that supervises P2 (DEB, whose ADR-032 describes them), two more tables with the same key: when each run began, and why a run failed.
  CatchUp     at startup, for each cron job: find its most recent scheduled fire time inside the lookback window; if the ledger has no finished run for it,
              run it once now, passing `moment=<the scheduled time>` so it does the work of that day and not of today.

The same mechanism runs while the scheduler is running (`run_missed`, on a timer the caller adds): a machine that sleeps through a fire time and wakes with the
process still alive has no start to make anything up at, and APScheduler drops what it slept through for longer than its grace. Run on a timer, the plan finds what was
missed since the last look and makes it up, under the same four rules and one more: a fire time is tried only a few times and never while a run of it is under way.

Four rules keep it safe:

  1. A ledger can only vouch for what it watched. The first time it is opened it records when it was "armed", and only fire times after that are ever caught
     up. Without this, the first start after installing would re-run this morning's brief, which already ran.
  2. Only the LATEST missed fire time of each job is made up, never every one: a morning brief for Thursday, made on Saturday, is noise.
  3. A run is recorded only when it finished without raising and the caller's own `succeeded(job_id, result)` agrees. A job that crashed, or that reports it
     had nothing to work from yet, is tried again at the next start.
  4. A run that is later than `grace` is "late": the caller's `hold(func)` decides how it is made safe (for a job that posts, to a person's approval and never
     automatically). A job that cannot be held is not caught up when late.

Nothing here knows what a job does. It reads APScheduler's own triggers and events.
"""

from __future__ import annotations

import inspect
import logging
import sqlite3
import threading
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobExecutionEvent,
    JobSubmissionEvent,
)
from apscheduler.triggers.cron import CronTrigger

logger = logging.getLogger("spine.scheduling.catchup")

DEFAULT_LOOKBACK = timedelta(hours=72)
DEFAULT_GRACE = timedelta(hours=6)  # the same tolerance scheduler.add_scheduled_jobs gives a late fire
DEFAULT_SETTLE = timedelta(minutes=10)  # a fire time this fresh is left to the scheduler's own run of it, which may be starting just now
DEFAULT_ATTEMPTS = 3  # how many times a running scheduler makes up one fire time: a job that keeps reporting it has nothing to work from is not hammered
DETAIL_LENGTH = 300  # a failure's reason is kept this short
SKIPPED_PREFIX = "skipped: "  # a reason that begins so is a run with nothing to do and nothing broken; DEB shows it as skipped, not failed
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS scheduler_runs (job_id TEXT NOT NULL, scheduled_for TEXT NOT NULL, ran_at TEXT NOT NULL, PRIMARY KEY (job_id, scheduled_for))",
    "CREATE TABLE IF NOT EXISTS scheduler_run_starts (job_id TEXT NOT NULL, scheduled_for TEXT NOT NULL, started_at TEXT NOT NULL, PRIMARY KEY (job_id, scheduled_for))",
    "CREATE TABLE IF NOT EXISTS scheduler_run_errors (job_id TEXT NOT NULL, scheduled_for TEXT NOT NULL, detail TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (job_id, scheduled_for))",
    "CREATE TABLE IF NOT EXISTS scheduler_ledger (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
)


def _utc(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        raise ValueError("a naive datetime has no instant: the scheduler works in timezone-aware times")
    return moment.astimezone(timezone.utc)


class RunLedger:
    """Which scheduled runs finished. `armed_at` is the first moment this ledger was opened: it only knows about what happened after."""

    def __init__(self, path: str | Path, *, now: datetime | None = None) -> None:
        self._path = str(path)
        with self._open() as conn:
            for statement in _SCHEMA:
                conn.execute(statement)
            conn.execute("INSERT OR IGNORE INTO scheduler_ledger (key, value) VALUES ('armed_at', ?)", (_utc(now or datetime.now(timezone.utc)).isoformat(),))

    @contextmanager
    def _open(self):
        conn = sqlite3.connect(self._path, timeout=30)
        try:
            with conn:  # commits on success, rolls back on error
                yield conn
        finally:
            conn.close()

    @property
    def armed_at(self) -> datetime:
        with self._open() as conn:
            return datetime.fromisoformat(conn.execute("SELECT value FROM scheduler_ledger WHERE key = 'armed_at'").fetchone()[0])

    def done(self, job_id: str, scheduled_for: datetime) -> bool:
        with self._open() as conn:
            return conn.execute("SELECT 1 FROM scheduler_runs WHERE job_id = ? AND scheduled_for = ?", (job_id, _utc(scheduled_for).isoformat())).fetchone() is not None

    def record(self, job_id: str, scheduled_for: datetime, ran_at: datetime | None = None) -> None:
        with self._open() as conn:
            conn.execute("INSERT OR REPLACE INTO scheduler_runs (job_id, scheduled_for, ran_at) VALUES (?, ?, ?)",
                         (job_id, _utc(scheduled_for).isoformat(), _utc(ran_at or datetime.now(timezone.utc)).isoformat()))

    def begin(self, job_id: str, scheduled_for: datetime, started_at: datetime | None = None) -> None:
        """Note that a run has begun. A fire time run again has one start, the latest: a start later than the last end is a new attempt."""
        with self._open() as conn:
            conn.execute("INSERT OR REPLACE INTO scheduler_run_starts (job_id, scheduled_for, started_at) VALUES (?, ?, ?)",
                         (job_id, _utc(scheduled_for).isoformat(), _utc(started_at or datetime.now(timezone.utc)).isoformat()))

    def unbegin(self, job_id: str, scheduled_for: datetime) -> None:
        """Take back the start of a run that never ran."""
        with self._open() as conn:
            conn.execute("DELETE FROM scheduler_run_starts WHERE job_id = ? AND scheduled_for = ?", (job_id, _utc(scheduled_for).isoformat()))

    def fail(self, job_id: str, scheduled_for: datetime, detail: str, at: datetime | None = None) -> None:
        """Note that a run did not do its work, and why in one short line. It is not a finished run, so the next start makes it up as before."""
        with self._open() as conn:
            conn.execute("INSERT OR REPLACE INTO scheduler_run_errors (job_id, scheduled_for, detail, at) VALUES (?, ?, ?, ?)",
                         (job_id, _utc(scheduled_for).isoformat(), detail[:DETAIL_LENGTH], _utc(at or datetime.now(timezone.utc)).isoformat()))

    def runs(self, job_id: str) -> list[datetime]:
        with self._open() as conn:
            return [datetime.fromisoformat(row[0]) for row in conn.execute("SELECT scheduled_for FROM scheduler_runs WHERE job_id = ? ORDER BY scheduled_for", (job_id,))]


def latest_fire(trigger: CronTrigger, now: datetime, since: datetime) -> datetime | None:
    """The most recent time `trigger` was due in (since, now], or None. Fire times are the trigger's own: its timezone, its days, its minute."""
    now, since = _utc(now), _utc(since)
    fire = trigger.get_next_fire_time(None, since + timedelta(microseconds=1))
    latest = None
    while fire is not None and _utc(fire) <= now:
        latest = fire
        fire = trigger.get_next_fire_time(fire, fire)
    return _utc(latest) if latest is not None else None


@dataclass(frozen=True)
class CatchUpItem:
    job_id: str
    scheduled_for: datetime  # UTC
    late: bool  # later than the grace
    func: Callable
    kwargs: dict = field(default_factory=dict)


class CatchUp:
    """Wires a ledger to a scheduler: records every finished run, and makes up the ones that were missed.

    `succeeded(job_id, result) -> bool`: whether a job's return value means it did its work (default: it returned without raising).
    `hold(func) -> dict | None`: the extra keyword arguments that make a late run safe (to be proposed to a person, never posted by itself); {} when the job
    needs none (it never posts); None when it cannot be made safe, and a late run of it is then not made up."""

    def __init__(
        self, scheduler, ledger: RunLedger, *, lookback: timedelta = DEFAULT_LOOKBACK, grace: timedelta = DEFAULT_GRACE,
        succeeded: Callable[[str, object], bool] | None = None, hold: Callable[[Callable], dict | None] | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc), why_not: Callable[[str, object], str] | None = None,
    ) -> None:
        self._scheduler, self._ledger = scheduler, ledger
        self._lookback, self._grace = lookback, grace
        self._succeeded = succeeded or (lambda job_id, result: True)
        self._hold = hold or (lambda func: None)
        self._why_not = why_not or (lambda job_id, result: "")  # the caller's words for a run that is not done
        self._clock = clock
        self._begun: set[tuple[str, datetime]] = set()  # runs whose start is noted and whose end is not yet
        self._ended_first: set[tuple[str, datetime]] = set()  # runs whose end was noted before their start was (see _on_submitted)
        self._lock = threading.Lock()
        self._made_up: dict[str, tuple[str, datetime]] = {}  # catch-up job id -> (the job it stands for, the fire time it makes up)
        self._queued: set[tuple[str, datetime]] = set()  # made-up runs handed to the scheduler and not yet ended
        self._attempts: dict[tuple[str, datetime], int] = {}  # how many times each fire time has been handed over

    def listen(self) -> None:
        """Record every run that begins, finishes or fails, live or made up. Call before the scheduler starts."""
        self._scheduler.add_listener(self._on_submitted, EVENT_JOB_SUBMITTED)
        self._scheduler.add_listener(self._on_executed, EVENT_JOB_EXECUTED)
        self._scheduler.add_listener(self._on_error, EVENT_JOB_ERROR)
        self._scheduler.add_listener(self._on_missed, EVENT_JOB_MISSED)

    def _stands_for(self, event_job_id: str, scheduled_for: datetime) -> tuple[str, datetime]:
        """The job and fire time a run stands for: a made-up run stands for the fire time it makes up, not for the moment it was handed over."""
        return self._made_up.get(event_job_id, (event_job_id, scheduled_for))

    def _on_submitted(self, event: JobSubmissionEvent) -> None:
        """The job has been handed to its executor, which is when it begins. Several fire times folded into one run stand for the latest."""
        job_id, scheduled_for = self._stands_for(event.job_id, event.scheduled_run_times[-1])
        if self._ended_already(job_id, scheduled_for):
            return  # a job that returns at once can end before the scheduler tells us it was handed over; a start after the end would read as a new run going
        self._noting(job_id, "start", lambda: self._ledger.begin(job_id, scheduled_for, self._clock()))

    def _ended_already(self, job_id: str, scheduled_for: datetime) -> bool:
        """True if this run's end came before the news of its start, which is then dropped. Otherwise the run is noted as begun."""
        key = (job_id, scheduled_for)
        with self._lock:
            if key in self._ended_first:
                self._ended_first.discard(key)
                return True
            self._begun.add(key)
            return False

    def _note_end(self, job_id: str, scheduled_for: datetime) -> None:
        key = (job_id, scheduled_for)
        with self._lock:
            self._queued.discard(key)
            if key in self._begun:
                self._begun.discard(key)
            else:
                self._ended_first.add(key)

    def _on_missed(self, event: JobExecutionEvent) -> None:
        """The scheduler handed the run over and then dropped it as too late (the machine slept past it), so it never ran. Left as begun it would look
        under way for as long as this process lives, and no later look would make it up."""
        job_id, scheduled_for = self._stands_for(event.job_id, event.scheduled_run_time)
        self._note_end(job_id, scheduled_for)
        self._noting(job_id, "missed", lambda: self._ledger.unbegin(job_id, scheduled_for))

    def _on_error(self, event: JobExecutionEvent) -> None:
        job_id, scheduled_for = self._stands_for(event.job_id, event.scheduled_run_time)
        self._note_end(job_id, scheduled_for)
        reason = f"{type(event.exception).__name__}: {event.exception}"
        self._noting(job_id, "failure", lambda: self._ledger.fail(job_id, scheduled_for, reason, self._clock()))

    def _on_executed(self, event: JobExecutionEvent) -> None:
        job_id, scheduled_for = self._stands_for(event.job_id, event.scheduled_run_time)
        self._note_end(job_id, scheduled_for)
        try:
            did_its_work = self._succeeded(job_id, event.retval)
        except Exception as exc:  # noqa: BLE001 - the caller's check must not take a job's thread down
            logger.error("catch_up_record_failed job=%s error=%s: %s", job_id, type(exc).__name__, exc)
            return
        if did_its_work:
            self._noting(job_id, "run", lambda: self._ledger.record(job_id, scheduled_for))
            return
        logger.warning("catch_up_not_recorded job=%s scheduled_for=%s reason=the job reported it had not done its work", job_id, scheduled_for)
        status = getattr(event.retval, "status", None)
        quiet = getattr(event.retval, "skip_reason", "")  # a job that found nothing to do, with nothing broken, says why
        reason = "the job reported it had not done its work" + (f" (status {status})" if status else "") + "; it is tried again at the next start"
        if quiet:
            reason = f"{SKIPPED_PREFIX}{quiet}"
        try:
            reason = self._why_not(job_id, event.retval) or reason
        except Exception as exc:  # noqa: BLE001 - as above: the run is still recorded as not done
            logger.error("catch_up_reason_failed job=%s error=%s: %s", job_id, type(exc).__name__, exc)
        self._noting(job_id, "failure", lambda: self._ledger.fail(job_id, scheduled_for, reason, self._clock()))

    @staticmethod
    def _noting(job_id: str, what: str, write: Callable[[], None]) -> None:
        """A ledger problem must not take a job's thread down: it is logged and the run goes on."""
        try:
            write()
        except Exception as exc:  # noqa: BLE001
            logger.error("catch_up_record_failed job=%s what=%s error=%s: %s", job_id, what, type(exc).__name__, exc)

    def plan(self, now: datetime | None = None) -> list[CatchUpItem]:
        """The runs to make up: for each cron job, its latest fire time since the ledger was armed and within the lookback, if no finished run is recorded for it."""
        now = _utc(now or datetime.now(timezone.utc))
        since = max(now - self._lookback, self._ledger.armed_at)
        items: list[CatchUpItem] = []
        for job in self._scheduler.get_jobs():
            if not isinstance(job.trigger, CronTrigger) or job.id in self._made_up:
                continue
            fire = latest_fire(job.trigger, now, since)
            if fire is None or self._ledger.done(job.id, fire):
                continue
            if "moment" not in inspect.signature(job.func).parameters:
                logger.warning("catch_up_skipped job=%s reason=the job cannot be told which moment to work for", job.id)
                continue
            late = now - fire > self._grace
            extra = self._hold(job.func) if late else {}
            if extra is None:
                logger.warning("catch_up_skipped job=%s scheduled_for=%s reason=it is late and cannot be held for a person's approval", job.id, fire.isoformat())
                continue
            items.append(CatchUpItem(job.id, fire, late, job.func, {**job.kwargs, **extra, "moment": fire}))
        return sorted(items, key=lambda item: item.scheduled_for)

    def schedule(self, items: list[CatchUpItem]) -> None:
        """Hand each run to the scheduler as a one-off job that starts now, on the scheduler's own threads (a slow model never holds up startup). The moment `plan`
        was asked about only decides what was missed; the run itself always starts at the real current time."""
        for item in items:
            once = f"{item.job_id}:catch-up:{item.scheduled_for.isoformat()}"
            key = (item.job_id, item.scheduled_for)
            with self._lock:
                self._queued.add(key)
                self._attempts[key] = self._attempts.get(key, 0) + 1
            self._made_up[once] = key
            self._scheduler.add_job(item.func, trigger="date", run_date=datetime.now(timezone.utc), kwargs=item.kwargs, id=once, replace_existing=True,
                                    misfire_grace_time=3600)

    def run_missed(
        self, now: datetime | None = None, *, settle: timedelta = DEFAULT_SETTLE, max_attempts: int = DEFAULT_ATTEMPTS
    ) -> list[CatchUpItem]:
        """What a running scheduler does on a timer: make up what it was not awake to run (a sleeping machine, a run that raised or reported it had nothing to work from).
        The same plan as at startup, less three things: a fire time younger than `settle` (the scheduler's own late run of it may be starting), one whose run is under
        way (the scheduler's, or one handed over earlier and not ended), and one already handed over `max_attempts` times. Never raises: the next look must still happen."""
        now = _utc(now or self._clock())
        try:
            items = [item for item in self.plan(now) if self._may_try(item, now, settle, max_attempts)]
            self.schedule(items)
        except Exception:
            logger.exception("catch_up_looking_for_missed_runs_failed")
            return []
        for item in items:
            logger.warning("catch_up_while_running job=%s scheduled_for=%s late=%s", item.job_id, item.scheduled_for.isoformat(), item.late)
        return items

    def _may_try(self, item: CatchUpItem, now: datetime, settle: timedelta, max_attempts: int) -> bool:
        key = (item.job_id, item.scheduled_for)
        with self._lock:
            under_way = key in self._begun or key in self._queued
            tried = self._attempts.get(key, 0)
        return not under_way and tried < max_attempts and now - item.scheduled_for >= settle
