"""P2 writes down when each scheduled run begins, and when one fails, in tables of their own, so DEB can say how long a run took,
see one that is still going, and name one that failed (DEB's ADR-032). Stand-in ledgers in a temporary folder; no live file is used."""

from __future__ import annotations

import sqlite3
import time as _time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from apscheduler.events import (
    EVENT_JOB_ERROR,
    EVENT_JOB_EXECUTED,
    EVENT_JOB_MISSED,
    EVENT_JOB_SUBMITTED,
    JobExecutionEvent,
    JobSubmissionEvent,
)
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from spine.scheduling.catchup import CatchUp, RunLedger

COLOMBO = ZoneInfo("Asia/Colombo")
ARMED = datetime(2026, 9, 15, 0, 0, tzinfo=timezone.utc)
SAT_MORNING = datetime(2026, 9, 19, 3, 0, tzinfo=timezone.utc)
FRIDAY_EIGHT = datetime(2026, 9, 18, 8, 0, tzinfo=COLOMBO)
STARTED = datetime(2026, 9, 18, 2, 30, 4, tzinfo=timezone.utc)


def rows(path, table):
    with closing(sqlite3.connect(path)) as conn:
        return conn.execute(f"SELECT * FROM {table} ORDER BY 1, 2").fetchall()


def job(moment=None, **kwargs):
    return None


@pytest.fixture
def db(tmp_path):
    return tmp_path / "ledger.db"


@pytest.fixture
def ledger(db):
    return RunLedger(db, now=ARMED)


def catch_up_for(ledger, *, succeeded=None, clock=lambda: STARTED):
    scheduler = BackgroundScheduler()
    scheduler.add_job(job, trigger=CronTrigger(day_of_week="mon-fri", hour=8, timezone=COLOMBO), id="morning", kwargs={"marker": "morning"})
    return CatchUp(scheduler, ledger, succeeded=succeeded, hold=lambda func: {}, clock=clock)


def submitted(job_id, *times):
    return JobSubmissionEvent(EVENT_JOB_SUBMITTED, job_id, "default", list(times))


def failed(job_id, scheduled_for, exception):
    return JobExecutionEvent(EVENT_JOB_ERROR, job_id, "default", scheduled_for, exception=exception)


def executed(job_id, scheduled_for, retval=None):
    return JobExecutionEvent(EVENT_JOB_EXECUTED, job_id, "default", scheduled_for, retval=retval)


# --- the ledger's two new tables -------------------------------------------------------------------------------------------------------------------


def test_the_ledger_makes_the_tables_of_starts_and_failures_with_the_others(db, ledger):
    with closing(sqlite3.connect(db)) as conn:
        names = {r[0]: [c[1] for c in conn.execute(f"PRAGMA table_info({r[0]})")] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}

    assert names["scheduler_run_starts"] == ["job_id", "scheduled_for", "started_at"]
    assert names["scheduler_run_errors"] == ["job_id", "scheduled_for", "detail", "at"]


def test_a_ledger_made_before_these_tables_gets_them_and_keeps_its_runs(db):
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE scheduler_runs (job_id TEXT NOT NULL, scheduled_for TEXT NOT NULL, ran_at TEXT NOT NULL, PRIMARY KEY (job_id, scheduled_for))")
        conn.execute("INSERT INTO scheduler_runs VALUES ('job', 'due', 'ran')")
        conn.commit()

    RunLedger(db, now=ARMED)

    assert rows(db, "scheduler_runs") == [("job", "due", "ran")]
    assert rows(db, "scheduler_run_starts") == [] and rows(db, "scheduler_run_errors") == []


def test_a_start_is_kept_in_utc_beside_the_slot_it_began_for(db, ledger):
    ledger.begin("morning", FRIDAY_EIGHT, STARTED)

    assert rows(db, "scheduler_run_starts") == [("morning", "2026-09-18T02:30:00+00:00", "2026-09-18T02:30:04+00:00")]


def test_a_slot_that_begins_again_has_one_start_the_latest(db, ledger):
    ledger.begin("morning", FRIDAY_EIGHT, STARTED)
    ledger.begin("morning", FRIDAY_EIGHT, STARTED + timedelta(hours=2))

    [(_job, _slot, began)] = rows(db, "scheduler_run_starts")
    assert began == "2026-09-18T04:30:04+00:00"


def test_a_failure_is_kept_with_a_short_reason(db, ledger):
    ledger.fail("morning", FRIDAY_EIGHT, "RuntimeError: " + "x" * 900, STARTED)

    [(job_id, slot, detail, at)] = rows(db, "scheduler_run_errors")
    assert (job_id, slot, at) == ("morning", "2026-09-18T02:30:00+00:00", "2026-09-18T02:30:04+00:00")
    assert detail.startswith("RuntimeError: xxx") and len(detail) <= 300


def test_a_start_or_failure_with_no_timezone_is_refused_not_guessed(ledger):
    with pytest.raises(ValueError, match="timezone-aware"):
        ledger.begin("job", datetime(2026, 9, 18, 8, 0), STARTED)  # noqa: DTZ001 - the point of the test
    with pytest.raises(ValueError, match="timezone-aware"):
        ledger.fail("job", FRIDAY_EIGHT, "x", datetime(2026, 9, 18, 8, 0))  # noqa: DTZ001


# --- what the scheduler's events write -------------------------------------------------------------------------------------------------------------


def test_a_job_handed_to_its_executor_notes_its_start_for_the_fire_time_it_stands_for(db, ledger):
    catch_up_for(ledger)._on_submitted(submitted("morning", FRIDAY_EIGHT))

    assert rows(db, "scheduler_run_starts") == [("morning", "2026-09-18T02:30:00+00:00", "2026-09-18T02:30:04+00:00")]
    assert rows(db, "scheduler_runs") == []  # a start is not a finished run


def test_a_job_that_ended_before_the_news_of_its_start_came_has_no_start_after_its_end(db, ledger):
    catch_up = catch_up_for(ledger, succeeded=lambda job_id, retval: True)

    catch_up._on_executed(executed("morning", FRIDAY_EIGHT))  # the scheduler tells of the hand-over after the job is already done
    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))

    assert rows(db, "scheduler_run_starts") == []
    assert len(rows(db, "scheduler_runs")) == 1


def missed(job_id, scheduled_for):
    return JobExecutionEvent(EVENT_JOB_MISSED, job_id, "default", scheduled_for)


@pytest.mark.parametrize("order", ["handed over first", "dropped first"])
def test_a_run_dropped_as_too_late_is_not_left_as_started_and_is_made_up_by_the_next_look(db, ledger, order):
    catch_up = catch_up_for(ledger)
    events = [(catch_up._on_submitted, submitted("morning", FRIDAY_EIGHT)), (catch_up._on_missed, missed("morning", FRIDAY_EIGHT))]
    for tell, event in events if order == "handed over first" else reversed(events):
        tell(event)

    assert rows(db, "scheduler_run_starts") == []
    assert not catch_up._begun


def test_after_a_sleep_the_running_scheduler_makes_up_what_it_dropped(tmp_path):
    scheduler = BackgroundScheduler()
    scheduler.add_job(job, trigger=CronTrigger(hour=8, timezone=timezone.utc), id="morning")
    ledger = RunLedger(tmp_path / "ledger.db", now=datetime(2026, 9, 14, tzinfo=timezone.utc))
    catch_up = CatchUp(scheduler, ledger, hold=lambda func: {})
    due = datetime(2026, 9, 18, 8, tzinfo=timezone.utc)
    catch_up._on_submitted(submitted("morning", due))
    catch_up._on_missed(missed("morning", due))

    made_up = catch_up.run_missed(due + timedelta(hours=8))

    assert [(item.job_id, item.scheduled_for, item.late) for item in made_up] == [("morning", due, True)]


def test_a_failure_before_the_news_of_the_start_is_the_same(db, ledger):
    catch_up = catch_up_for(ledger)

    catch_up._on_error(failed("morning", FRIDAY_EIGHT, RuntimeError("x")))
    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))

    assert rows(db, "scheduler_run_starts") == []


def test_a_run_tried_again_has_its_new_start_noted_as_usual(db, ledger):
    catch_up = catch_up_for(ledger)

    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))
    catch_up._on_error(failed("morning", FRIDAY_EIGHT, RuntimeError("x")))
    later = [STARTED + timedelta(hours=1)]
    catch_up._clock = lambda: later[0]
    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))

    [(_job, _slot, began)] = rows(db, "scheduler_run_starts")
    assert began == "2026-09-18T03:30:04+00:00"


def test_a_rerun_that_ends_before_the_news_of_its_start_does_not_borrow_the_first_runs_note(db, ledger):
    catch_up = catch_up_for(ledger)
    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))
    catch_up._on_error(failed("morning", FRIDAY_EIGHT, RuntimeError("x")))
    catch_up._clock = lambda: STARTED + timedelta(hours=1)

    catch_up._on_error(failed("morning", FRIDAY_EIGHT, RuntimeError("y")))  # the rerun is over before its start is told
    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))

    [(_job, _slot, began)] = rows(db, "scheduler_run_starts")
    assert began == "2026-09-18T02:30:04+00:00"  # still the first run's start; no start later than the last end


def test_when_several_fire_times_were_folded_into_one_run_the_latest_is_the_one_noted(db, ledger):
    catch_up_for(ledger)._on_submitted(submitted("morning", FRIDAY_EIGHT - timedelta(days=1), FRIDAY_EIGHT))

    [(_job, slot, _began)] = rows(db, "scheduler_run_starts")
    assert slot == "2026-09-18T02:30:00+00:00"


def test_a_made_up_run_notes_its_start_under_the_job_and_fire_time_it_makes_up(db, ledger):
    catch_up = catch_up_for(ledger)
    items = catch_up.plan(SAT_MORNING)
    catch_up.schedule(items)

    catch_up._on_submitted(submitted(f"morning:catch-up:{items[0].scheduled_for.isoformat()}", SAT_MORNING))

    [(job_id, slot, _began)] = rows(db, "scheduler_run_starts")
    assert (job_id, slot) == ("morning", "2026-09-18T02:30:00+00:00")


def test_a_job_that_raises_is_a_failure_with_its_reason_and_is_not_a_finished_run(db, ledger):
    catch_up_for(ledger)._on_error(failed("morning", FRIDAY_EIGHT, RuntimeError("Jira said no")))

    assert rows(db, "scheduler_run_errors") == [("morning", "2026-09-18T02:30:00+00:00", "RuntimeError: Jira said no", "2026-09-18T02:30:04+00:00")]
    assert rows(db, "scheduler_runs") == []


def test_a_made_up_run_that_raises_is_a_failure_of_the_fire_time_it_made_up(db, ledger):
    catch_up = catch_up_for(ledger)
    items = catch_up.plan(SAT_MORNING)
    catch_up.schedule(items)

    catch_up._on_error(failed(f"morning:catch-up:{items[0].scheduled_for.isoformat()}", SAT_MORNING, ValueError("bad")))

    [(job_id, slot, detail, _at)] = rows(db, "scheduler_run_errors")
    assert (job_id, slot, detail) == ("morning", "2026-09-18T02:30:00+00:00", "ValueError: bad")


def test_a_job_that_says_it_did_not_do_its_work_is_a_failure_that_is_tried_again(db, ledger):
    class Result:
        status = "no_record"

    catch_up = catch_up_for(ledger, succeeded=lambda job_id, result: False)

    catch_up._on_executed(executed("morning", FRIDAY_EIGHT, retval=Result()))

    assert rows(db, "scheduler_runs") == []
    [(_job, _slot, detail, _at)] = rows(db, "scheduler_run_errors")
    assert "had not done its work" in detail and "no_record" in detail and "next start" in detail


def test_a_job_that_did_its_work_leaves_no_failure(db, ledger):
    catch_up_for(ledger)._on_executed(executed("morning", FRIDAY_EIGHT))

    assert len(rows(db, "scheduler_runs")) == 1 and rows(db, "scheduler_run_errors") == []


def test_a_ledger_that_cannot_be_written_never_takes_a_job_down(db, ledger):
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("DROP TABLE scheduler_run_starts")
        conn.execute("DROP TABLE scheduler_run_errors")
        conn.commit()
    catch_up = catch_up_for(ledger, succeeded=lambda job_id, result: False)

    catch_up._on_submitted(submitted("morning", FRIDAY_EIGHT))  # none of these may raise
    catch_up._on_error(failed("morning", FRIDAY_EIGHT, RuntimeError("x")))
    catch_up._on_executed(executed("morning", FRIDAY_EIGHT))


# --- the real scheduler ----------------------------------------------------------------------------------------------------------------------------


def _wait_for(check, seconds=5.0):
    deadline = _time.monotonic() + seconds
    while _time.monotonic() < deadline:
        if check():
            return True
        _time.sleep(0.02)
    return False


def _run_one(db, func):
    """Run `func` once on a real scheduler with the listeners on, and return the ledger."""
    ledger = RunLedger(db, now=ARMED)
    scheduler = BackgroundScheduler()
    CatchUp(scheduler, ledger, hold=lambda f: {}).listen()
    scheduler.start()
    try:
        scheduler.add_job(func, trigger="date", run_date=datetime.now(timezone.utc), id="real")
        assert _wait_for(lambda: rows(db, "scheduler_runs") or rows(db, "scheduler_run_errors"))
    finally:
        scheduler.shutdown(wait=True)
    return ledger


def test_on_a_real_scheduler_the_start_is_there_while_the_job_runs_and_the_finish_after(db):
    seen = {}

    def work():
        _wait_for(lambda: rows(db, "scheduler_run_starts"))  # the scheduler's news of the start follows the hand-over by moments
        seen["starts"], seen["runs"] = rows(db, "scheduler_run_starts"), rows(db, "scheduler_runs")

    _run_one(db, work)

    assert len(seen["starts"]) == 1 and seen["runs"] == []
    assert len(rows(db, "scheduler_runs")) == 1 and rows(db, "scheduler_run_errors") == []


def test_on_a_real_scheduler_a_job_that_raises_has_a_start_and_a_failure_and_no_finish(db):
    def broken():
        raise RuntimeError("the tracker is down")

    _run_one(db, broken)

    assert len(rows(db, "scheduler_run_starts")) == 1
    assert [r[2] for r in rows(db, "scheduler_run_errors")] == ["RuntimeError: the tracker is down"]
    assert rows(db, "scheduler_runs") == []
