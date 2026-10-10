"""The end-of-day tracker delta, scheduled live for a real channel (opt-in).

It compares the tracker at the day's morning with the tracker in the evening and proposes what changed to a channel, a few minutes after that channel's evening summary.
A day on which nothing changed posts nothing. It has its own proposal key, so it never collides with the channel's evening summary.
"""

from __future__ import annotations

import inspect
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, time, timezone
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from p1.adapters.teams_publisher_mock import LogPublisher
from spine.approval.proposals import PENDING, ProposalStore
from spine.llm.gateway import LLMGatewayError

from pm.approval import service
from pm.approval.service import ApprovalPolicy
from pm.jobs import tracker_delta_job as job
from pm.jobs.end_of_day_job import run_end_of_day_job
from pm.jobs.proposal_flow import ALREADY_PROPOSED, PROPOSED
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.scheduling import catch_up, tracker_delta
from pm.scheduling.config import ProjectScheduleConfig
from pm.state.store import list_snapshot_timestamps

REPO = Path(__file__).resolve().parents[2]
CHANNEL = "19:real-channel@thread.tacv2"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MANUAL = ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}))
WORKING_DAY_EVENING = datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc)  # Wed 17:00 in Colombo: the seed has PM-016 finished that morning
QUIET_EVENING = datetime(2026, 9, 22, 11, 30, tzinfo=timezone.utc)  # a day on which nothing in the tracker moves


def config(**changes) -> ProjectScheduleConfig:
    base = {"channel_id": CHANNEL, "timezone": "Asia/Colombo", "working_days": DAYS, "morning_brief_time": time(8, 0), "end_of_day_time": time(17, 45)}
    return ProjectScheduleConfig(**{**base, **changes})


def run(db, moment=WORKING_DAY_EVENING, gateway=None, cfg=None, policy=MANUAL):
    return job.run_tracker_delta_job(cfg or config(), "real-channel", gateway if gateway is not None else ScriptedSummaryGateway(), moment=moment, db_path=db, policy=policy)


def proposals(db):
    return ProposalStore(db).list_by_status(PENDING)


# --- what it makes ---------------------------------------------------------------------------------------------------------------------------


def test_a_day_with_a_change_proposes_what_changed_to_the_channel_under_its_own_title(seeded_db_path):
    result = run(seeded_db_path)

    assert result.status == job.SUMMARISED and "PM-016" in result.changed_items and result.delivery_status == PROPOSED
    (proposal,) = proposals(seeded_db_path)
    assert proposal.payload["kind"] == "tracker_delta" and proposal.payload["target_channel"] == CHANNEL
    assert proposal.payload["content"].startswith("Tracker changes — 2026-09-16") and "PM-016 moved from in_progress to done" in proposal.payload["content"]


def test_a_day_with_no_change_makes_no_proposal_and_never_calls_the_model(seeded_db_path):
    gateway = ScriptedSummaryGateway()

    result = run(seeded_db_path, moment=QUIET_EVENING, gateway=gateway)

    assert result.status == job.SKIPPED_QUIET and result.changed_items == [] and result.proposal_id is None
    assert gateway.calls == 0 and proposals(seeded_db_path) == []


def test_a_day_the_channel_does_not_work_makes_nothing(seeded_db_path):
    saturday = datetime(2026, 9, 19, 11, 30, tzinfo=timezone.utc)

    result = run(seeded_db_path, moment=saturday, cfg=config(working_days=["Mon", "Tue", "Wed", "Thu", "Fri"]))

    assert result.status == job.SKIPPED_NON_WORKING_DAY and proposals(seeded_db_path) == []


def test_running_it_twice_for_the_same_day_finds_the_first_proposal(seeded_db_path):
    first, second = run(seeded_db_path), run(seeded_db_path)

    assert second.delivery_status == ALREADY_PROPOSED and second.proposal_id == first.proposal_id and len(proposals(seeded_db_path)) == 1


def test_the_morning_state_is_rebuilt_from_the_transitions_and_says_so(seeded_db_path):
    result = run(seeded_db_path)

    assert result.morning_source == "reconstructed" and "reconstructed morning state" in result.detail


def test_it_stores_no_snapshot_to_do_its_work(seeded_db_path):
    before = list_snapshot_timestamps(seeded_db_path)

    run(seeded_db_path)

    assert list_snapshot_timestamps(seeded_db_path) == before


# --- it does not collide with the channel's evening summary ----------------------------------------------------------------------------------


def test_a_channel_gets_both_its_evening_summary_and_the_delta_whichever_is_made_first(seeded_db_path):
    run_end_of_day_job(config(), ScriptedSummaryGateway(), moment=WORKING_DAY_EVENING, db_path=seeded_db_path, policy=MANUAL)  # the evening summary first
    delta = run(seeded_db_path)

    assert delta.delivery_status == PROPOSED  # not ALREADY_PROPOSED: it is not the evening summary's proposal
    assert len(proposals(seeded_db_path)) == 2


def test_the_delta_first_then_the_evening_summary_also_makes_both(tmp_path, seeded_db_path):
    delta = run(seeded_db_path)
    summary = run_end_of_day_job(config(), ScriptedSummaryGateway(), moment=WORKING_DAY_EVENING, db_path=seeded_db_path, policy=MANUAL)

    assert delta.delivery_status == PROPOSED and summary.delivery_status == PROPOSED and delta.proposal_id != summary.proposal_id


def test_the_two_are_told_apart_in_the_pending_list(seeded_db_path):
    run_end_of_day_job(config(), ScriptedSummaryGateway(), moment=WORKING_DAY_EVENING, db_path=seeded_db_path, policy=MANUAL)
    run(seeded_db_path)

    summaries = sorted(p.summary.split(" for ")[0] for p in service.list_pending_approvals(db_path=seeded_db_path))

    assert summaries == ["End-of-day summary", "Tracker changes"]


# --- approval and sending --------------------------------------------------------------------------------------------------------------------


def test_approving_the_delta_posts_it_with_its_title_to_the_channel_and_nothing_goes_out_before(seeded_db_path, tmp_path, monkeypatch):
    monkeypatch.setenv("PM_APPROVER_IDS", "sharon.silva")
    log = LogPublisher(tmp_path / "log.jsonl")
    result = run(seeded_db_path)
    assert log.read_log() == []

    sent = service.approve_and_send(result.proposal_id, approver_id="sharon.silva", publisher=log, db_path=seeded_db_path)

    assert sent.outcome == "sent"
    (posted,) = log.read_log()
    text = json.dumps(posted, ensure_ascii=False)
    assert "Tracker changes — 2026-09-16" in text and CHANNEL in text


def test_with_auto_approve_on_it_is_sent_by_the_system_like_the_other_summaries(seeded_db_path, tmp_path):
    log = LogPublisher(tmp_path / "log.jsonl")
    auto = ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}), auto_approve=True, auto_approve_requires_first_human=False)

    result = job.run_tracker_delta_job(config(), "real-channel", ScriptedSummaryGateway(), moment=WORKING_DAY_EVENING, db_path=seeded_db_path, publisher=log, policy=auto)

    assert result.delivery_status == "auto_sent" and len(log.read_log()) == 1


# --- a model that is down loses nothing ------------------------------------------------------------------------------------------------------


class Unavailable:
    calls = 0

    def generate(self, prompt, **kwargs):
        Unavailable.calls += 1
        raise LLMGatewayError("rate-limited after 4 attempts")


def test_a_model_that_is_down_still_proposes_the_recorded_changes(seeded_db_path):
    result = run(seeded_db_path, gateway=Unavailable())

    assert result.status == job.SUMMARISED
    (proposal,) = proposals(seeded_db_path)
    assert "PM-016" in proposal.payload["content"] and "as recorded" in proposal.payload["content"].lower()


def test_a_comparison_that_cannot_be_made_is_reported_not_raised(tmp_path):
    result = run(tmp_path / "empty.db")  # a database with no tables

    assert result.status == job.FAILED and "comparison failed" in result.detail


# --- when it runs ----------------------------------------------------------------------------------------------------------------------------


def test_the_delta_runs_five_minutes_after_the_channels_evening_summary():
    assert tracker_delta.delta_time(config(end_of_day_time=time(17, 45))) == time(17, 50)
    assert tracker_delta.delta_time(config(end_of_day_time=time(13, 15))) == time(13, 20)


def test_an_evening_summary_just_before_midnight_does_not_push_the_delta_into_the_next_day():
    assert tracker_delta.delta_time(config(end_of_day_time=time(23, 58))) == time(23, 59)


def test_one_job_per_channel_in_the_channels_own_timezone_and_none_when_it_is_not_added(seeded_db_path):
    scheduler = BackgroundScheduler()
    colombo, new_york = config(), config(channel_id="19:other@thread.tacv2", timezone="America/New_York", end_of_day_time=time(13, 15))

    assert scheduler.get_jobs() == []
    tracker_delta.add_tracker_delta_jobs(scheduler, [(colombo, "one"), (new_york, "two")], ScriptedSummaryGateway(), db_path=seeded_db_path)

    jobs = {j.id: j for j in scheduler.get_jobs()}
    assert set(jobs) == {f"pm:tracker_delta:{CHANNEL}", "pm:tracker_delta:19:other@thread.tacv2"}
    assert str(jobs[f"pm:tracker_delta:{CHANNEL}"].trigger.timezone) == "Asia/Colombo" and str(jobs["pm:tracker_delta:19:other@thread.tacv2"].trigger.timezone) == "America/New_York"
    assert all(j.kwargs["db_path"] == seeded_db_path and "moment" in inspect.signature(j.func).parameters for j in jobs.values())  # catch-up can tell it which moment to work for


def test_the_catch_up_counts_a_summarised_a_quiet_and_a_non_working_run_as_done_and_a_failure_as_not():
    class Result:
        def __init__(self, status):
            self.status = status

    done = [catch_up.succeeded("pm:tracker_delta:x", Result(s)) for s in (job.SUMMARISED, job.SKIPPED_QUIET, job.SKIPPED_NON_WORKING_DAY)]

    assert done == [True, True, True] and catch_up.succeeded("pm:tracker_delta:x", Result(job.FAILED)) is False


# --- the scheduler script --------------------------------------------------------------------------------------------------------------------


def schedule_lines(*args, **env):
    clean = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "PM_TRACKER_DELTA": "", "PM_CHANNEL_BRIEFS": "", "PM_WEEKLY_REPORT": "", **env}  # set, even if empty: .env cannot override
    done = subprocess.run([sys.executable, "scripts/run_scheduler.py", "--print-schedule", *args], cwd=REPO, env=clean, capture_output=True, text=True, timeout=120, check=False)
    return done.stdout


def test_the_scheduler_shows_no_delta_unless_asked_and_shows_each_channels_when_asked(tmp_path):
    channels = ["--channel-briefs", "p1-agent-test,teams-agent-test", "--db", str(tmp_path / "x.db")]

    without, with_flag = schedule_lines(*channels), schedule_lines("--tracker-delta", *channels)

    assert "tracker_delta" not in without and "channel_evening" in without
    assert with_flag.count("tracker_delta") == 2 and "posts only when something changed" in with_flag


def test_the_flag_can_also_be_set_in_the_environment(tmp_path):
    out = schedule_lines("--channel-briefs", "p1-agent-test", "--db", str(tmp_path / "x.db"), PM_TRACKER_DELTA="1")

    assert out.count("tracker_delta") == 1


def test_the_flag_without_channels_says_so_instead_of_scheduling_nothing_quietly(tmp_path):
    out = schedule_lines("--tracker-delta", "--db", str(tmp_path / "x.db"))

    assert "--tracker-delta needs --channel-briefs" in out and "tracker_delta  " not in out


def _db_has(path: Path, table: str) -> bool:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None
    finally:
        conn.close()


def test_print_schedule_with_the_flag_writes_nothing(tmp_path):
    db = tmp_path / "x.db"

    schedule_lines("--tracker-delta", "--channel-briefs", "p1-agent-test", "--db", str(db))

    assert not db.exists()
