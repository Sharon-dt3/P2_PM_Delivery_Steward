"""A full cycle: every job the scheduler would run, run once now, then exit (DEB's "run once", ADR-018).

The cycle takes the jobs from the scheduler itself, so it can never run something the scheduler would
not, nor leave out something it would. Nothing is limited: each job runs completely and makes the
same output it makes on its schedule. Whether that output goes to the log or to Teams is decided by
the mode, as it always is.
"""

from __future__ import annotations

import importlib.util
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from spine.approval.proposals import PENDING, ProposalStore

from pm.approval.service import list_pending_approvals
from pm.scheduling.full_cycle import JobOutcome, run_full_cycle

MOMENT = datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc)


def _scheduler_with(*jobs) -> BackgroundScheduler:
    scheduler = BackgroundScheduler()
    for job_id, function, kwargs in jobs:
        scheduler.add_job(function, "cron", hour=8, id=job_id, kwargs=kwargs)
    return scheduler


def test_every_job_in_the_scheduler_runs_once_with_its_own_settings():
    calls: list[tuple[str, dict]] = []

    def job(**kwargs):
        calls.append(("job", kwargs))
        return "done"

    scheduler = _scheduler_with(("a", job, {"channel": "one"}), ("b", job, {"channel": "two"}))

    outcomes = run_full_cycle(scheduler, MOMENT)

    assert [outcome.job_id for outcome in outcomes] == ["a", "b"]
    assert all(outcome.ok for outcome in outcomes)
    assert sorted(kwargs["channel"] for _, kwargs in calls) == ["one", "two"]


def test_the_chosen_moment_is_passed_to_jobs_that_accept_one():
    seen: dict[str, object] = {}

    def timed(moment=None):
        seen["timed"] = moment
        return "done"

    def untimed():
        seen["untimed"] = True
        return "done"

    run_full_cycle(_scheduler_with(("t", timed, {}), ("u", untimed, {})), MOMENT)

    assert seen == {"timed": MOMENT, "untimed": True}


def test_one_job_failing_does_not_stop_the_others_and_is_reported():
    ran: list[str] = []

    def broken():
        raise RuntimeError("the model is down")

    def fine():
        ran.append("fine")
        return "done"

    outcomes = run_full_cycle(_scheduler_with(("broken", broken, {}), ("fine", fine, {})), MOMENT)

    assert ran == ["fine"]
    by_id = {outcome.job_id: outcome for outcome in outcomes}
    assert not by_id["broken"].ok and "the model is down" in by_id["broken"].detail
    assert by_id["fine"].ok


def test_an_outcome_reads_as_one_line():
    assert JobOutcome("pm:x", True, "").line() == "ok      pm:x"
    assert JobOutcome("pm:x", True, "summarised").line() == "ok      pm:x  summarised"
    assert JobOutcome("pm:x", False, "boom").line() == "FAILED  pm:x: boom"


def _one(result):
    return run_full_cycle(_scheduler_with(("pm:x", lambda: result, {})), MOMENT)[0]


def test_a_job_that_returns_nothing_is_a_failure_because_it_has_swallowed_its_own_error():
    outcome = _one(None)

    assert not outcome.ok and "no result" in outcome.detail


@pytest.mark.parametrize("status", ["failed", "auto_send_failed"])
def test_a_failed_status_is_a_failure_even_though_nothing_was_raised(status):
    assert not _one(SimpleNamespace(status="summarised", delivery_status=status, detail="the send failed")).ok
    assert not _one(SimpleNamespace(status=status, delivery_status="", detail="x")).ok


def test_a_job_that_skipped_or_proposed_is_not_a_failure_and_says_what_it_did():
    outcome = _one(SimpleNamespace(status="skipped_quiet", delivery_status="", detail="x"))

    assert outcome.ok and outcome.detail == "skipped_quiet"


@pytest.fixture()
def runner():
    path = Path(__file__).parents[2] / "scripts" / "run_scheduler.py"
    spec = importlib.util.spec_from_file_location("run_scheduler_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("TEAMS_PUBLISHER_LOG_PATH", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv("PM_HEARTBEAT_PATH", str(tmp_path / "beat" / "scheduler.beat"))
    monkeypatch.delenv("PM_AUTO_APPROVE", raising=False)
    monkeypatch.delenv("PM_CHANNEL_BRIEFS", raising=False)


def _cycle(runner, db_path, *extra):
    return runner.main(["--db", str(db_path), "--once", "--job", "all", "--at", "2026-09-16T08:00",
                        "--gateway", "scripted", "--weekly-gateway", "scripted", "--mode", "log-only", *extra])


def test_the_script_runs_the_whole_schedule_once_and_proposes_the_brief(runner, seeded_db_path, capsys):
    code = _cycle(runner, seeded_db_path)

    out = capsys.readouterr().out
    assert code == 0
    assert "morning_brief" in out and "end_of_day" in out
    (pending, *_) = list_pending_approvals(db_path=seeded_db_path)
    assert ProposalStore(seeded_db_path).get(pending.proposal_id).status == PENDING


def test_the_script_includes_the_weekly_report_when_it_is_on(runner, seeded_db_path, capsys):
    _cycle(runner, seeded_db_path, "--weekly-report")

    assert "weekly_report" in capsys.readouterr().out


def test_a_full_cycle_leaves_no_heartbeat_and_does_not_start_the_scheduler(runner, seeded_db_path, tmp_path, capsys):
    _cycle(runner, seeded_db_path)

    assert "Scheduler running" not in capsys.readouterr().out
    assert not (tmp_path / "beat" / "scheduler.beat").exists()


def test_the_exit_code_is_1_when_any_job_failed_and_the_report_says_which(runner, capsys):
    code = runner._print_cycle([JobOutcome("pm:a", True, "summarised"), JobOutcome("pm:b", False, "the model is down")])

    out = capsys.readouterr().out
    assert code == 1
    assert "FAILED  pm:b: the model is down" in out and "Full cycle: 1 of 2 jobs ran. 1 failed" in out


def test_the_exit_code_is_0_when_every_job_ran(runner, capsys):
    assert runner._print_cycle([JobOutcome("pm:a", True), JobOutcome("pm:b", True)]) == 0
    assert "Full cycle: 2 of 2 jobs ran." in capsys.readouterr().out
