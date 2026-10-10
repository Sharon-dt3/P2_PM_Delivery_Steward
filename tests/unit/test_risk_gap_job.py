"""Gap detection on a schedule, and the matching that keeps it from proposing what is already there.

A blocker is covered when a risk-log entry names the item, or cites the exact message the item was created from. Entries made from a channel record carry no item link
but do say which message they came from, so without the second rule the scheduled job would propose a near-duplicate of each of them every morning.
"""

from __future__ import annotations

import inspect
import sqlite3
import subprocess
import sys
from datetime import datetime, time, timezone
from pathlib import Path

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from spine.approval.proposals import PENDING, REJECTED, ProposalStore

from pm.adapters.risk_log import Risk
from pm.adapters.tracker import Assignee, Sprint
from pm.approval import service
from pm.jobs import risk_gap_job as job
from pm.risk.gaps import covered_items, find_gaps
from pm.scheduling import catch_up, risk_gaps
from pm.scheduling.config import ProjectScheduleConfig
from pm.state.snapshot import ChannelSnapshot, NormalizedItem, ProjectSnapshot

REPO = Path(__file__).resolve().parents[2]
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MOMENT = datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)  # in the seeded sprint: PM-014 and PM-015 are blocked and have no risk-log entry


def config(**changes) -> ProjectScheduleConfig:
    base = {"channel_id": "19:real@thread.tacv2", "timezone": "Asia/Colombo", "working_days": DAYS, "morning_brief_time": time(8, 0), "end_of_day_time": time(17, 45)}
    return ProjectScheduleConfig(**{**base, **changes})


@pytest.fixture(autouse=True)
def _no_age_requirement_unless_a_test_sets_one(monkeypatch):
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "0")
    monkeypatch.delenv("PM_RISK_PROMOTION_CONFIG", raising=False)


def run(db, moment=MOMENT, cfg=None):
    return job.run_risk_gap_job(cfg or config(), "scripted", moment=moment, db_path=db)


def proposals(db, status=PENDING):
    return ProposalStore(db).list_by_status(status)


# --- the matching ---------------------------------------------------------------------------------------------------------------------------


def blocked(item_id, source_message_id=None, title="The staging key was not provided"):
    return NormalizedItem(id=item_id, title=title, status="blocked", raw_status="blocked", sprint_id="sprint-13", assignee_id=None, created_at="2026-09-10T00:00:00+00:00",
                          blocked_since="2026-09-12", source_message_id=source_message_id)


def risk(risk_id, text="", item=None, status="open", title="t"):
    return Risk(id=risk_id, title=title, description=text, severity="low", status=status, related_item_id=item, opened_at="2026-09-10")


def snapshot(items, risks):
    return ProjectSnapshot(
        taken_at="2026-09-18T12:00:00+00:00", items=items, commits=[], channel=ChannelSnapshot(channel_id="c", messages=[]),
        sprints=[Sprint(id="sprint-13", display_name="Sprint 13", start_date="2026-09-07", end_date="2026-09-20")],
        risks=risks, roster=[Assignee(id="a", display_name="A")], timezone="UTC",
    )


CITING = "The staging key was not provided. (From teams-agent-test message 1791364176238 on 2026-10-07.)"


def test_an_entry_that_cites_the_message_an_item_was_created_from_covers_that_item():
    snap = snapshot([blocked("PM-031", "1791364176238")], [risk("RISK-004", CITING)])

    assert covered_items(snap) == {"PM-031"} and find_gaps(snap) == []


def test_an_entry_that_names_the_item_still_covers_it_whatever_its_status():
    snap = snapshot([blocked("PM-031", "1791364176238")], [risk("RISK-004", "no citation here", item="PM-031", status="closed")])

    assert covered_items(snap) == {"PM-031"}


@pytest.mark.parametrize("text", [
    "(From teams-agent-test message 1791364176238 on 2026-10-07.)",
    "(from message 1791364176238.)",
    "message 1791364176238: the key was not provided",
    "see (message 1791364176238), which says so",
    "message 1791364176238, then another",
    "message 1791364176238",
])
def test_the_citation_is_found_whatever_punctuation_follows_the_id(text):
    snap = snapshot([blocked("PM-031", "1791364176238")], [risk("RISK-004", text)])

    assert covered_items(snap) == {"PM-031"}


def test_the_message_id_may_be_in_the_title_and_the_citation_may_end_a_sentence():
    snap = snapshot([blocked("PM-031", "1791364176238")], [risk("RISK-004", "nothing", title="Staging key (from message 1791364176238.)")])

    assert covered_items(snap) == {"PM-031"}


@pytest.mark.parametrize("text", [
    "The staging key was not provided. (From teams-agent-test message 1791364176999 on 2026-10-07.)",  # another message
    "message 17913641762380 is a different message",  # a longer id that merely starts with it
    "message 179136417623 is not it either",  # a shorter id that is a prefix of it
    "The staging key was not provided, as PM-031's title says.",  # similar wording, no citation: never a match
    "1791364176238 on its own, without the word message",  # the id with nothing saying it is a message
])
def test_a_near_miss_covers_nothing(text):
    snap = snapshot([blocked("PM-031", "1791364176238")], [risk("RISK-004", text, title=blocked("x").title)])

    assert covered_items(snap) == set() and [g.item_id for g in find_gaps(snap)] == ["PM-031"]


def test_an_item_with_no_source_message_can_only_be_covered_by_name():
    snap = snapshot([blocked("PM-031", None)], [risk("RISK-004", CITING)])

    assert covered_items(snap) == set()


def test_each_citation_covers_its_own_item_only():
    items = [blocked("PM-031", "1791364176238"), blocked("PM-032", "1791364185931")]

    snap = snapshot(items, [risk("RISK-004", CITING)])

    assert covered_items(snap) == {"PM-031"} and [g.item_id for g in find_gaps(snap)] == ["PM-032"]


# --- the job ----------------------------------------------------------------------------------------------------------------------------------


def test_the_seeded_blockers_with_no_entry_are_proposed_and_nothing_is_written_to_the_risk_log(seeded_db_path):
    before = _risk_count(seeded_db_path)

    result = run(seeded_db_path)

    assert result.status == job.PROPOSED and sorted(result.items) == ["PM-014", "PM-015"]
    assert sorted(p.payload["item_id"] for p in proposals(seeded_db_path)) == ["PM-014", "PM-015"]
    assert _risk_count(seeded_db_path) == before  # a proposal is not an entry


def _risk_count(db):
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT COUNT(*) FROM risks").fetchone()[0]
    finally:
        conn.close()


def test_the_threshold_decides_which_blockers_are_old_enough_to_propose(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "2")  # PM-014 has been blocked 4 days at this moment, PM-015 only 1

    result = run(seeded_db_path)

    assert result.status == job.PROPOSED and result.items == ["PM-014"]


def test_running_it_again_the_same_day_proposes_nothing_new(seeded_db_path):
    run(seeded_db_path)

    again = run(seeded_db_path)

    assert again.status == job.NOTHING_NEW and again.proposals == [] and len(proposals(seeded_db_path)) == 2


def test_a_blocker_a_person_rejected_is_not_proposed_again(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_APPROVER_IDS", "sharon.silva")
    first = run(seeded_db_path)
    rejected = next(p for p in proposals(seeded_db_path) if p.payload["item_id"] == "PM-014")
    service.reject(rejected.id, approver_id="sharon.silva", reason="duplicate", db_path=seeded_db_path)

    again = run(seeded_db_path)

    assert first.status == job.PROPOSED and again.status == job.NOTHING_NEW
    assert [p.payload["item_id"] for p in proposals(seeded_db_path, REJECTED)] == ["PM-014"]


def test_a_blocker_covered_by_an_entry_citing_its_message_is_not_proposed(seeded_db_path):
    conn = sqlite3.connect(seeded_db_path)  # PM-014 was created from message proj-gamma-0192; an entry made from the same message exists, with no item link
    conn.execute("INSERT INTO risks (id, title, description, severity, status, related_item_id, opened_at, source) VALUES "
                 "('RISK-050', 'Search index blocked', 'Search index blocked on the staging migration. (From proj-gamma message proj-gamma-0192 on 2026-09-08.)', 'low', 'open', NULL, '2026-09-10', 'seed')")
    conn.commit()
    conn.close()

    result = run(seeded_db_path)

    assert result.status == job.PROPOSED and result.items == ["PM-015"]


def test_a_day_the_project_does_not_work_makes_nothing(seeded_db_path):
    saturday = datetime(2026, 9, 19, 12, 0, tzinfo=timezone.utc)

    result = run(seeded_db_path, moment=saturday, cfg=config(working_days=["Mon", "Tue", "Wed", "Thu", "Fri"]))

    assert result.status == job.SKIPPED_NON_WORKING_DAY and proposals(seeded_db_path) == []


def test_blockers_that_are_not_old_enough_make_nothing_and_never_ask_for_a_model(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "400")
    monkeypatch.setattr(job, "_gateway", lambda kind, gaps: pytest.fail("a model was set up for a day with nothing to propose"))

    result = job.run_risk_gap_job(config(), "llm", moment=MOMENT, db_path=seeded_db_path)

    assert result.status == job.NOTHING_NEW and proposals(seeded_db_path) == []


def test_an_unusable_threshold_is_reported_and_proposes_nothing(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "soon")

    result = run(seeded_db_path)

    assert result.status == job.FAILED and "promotion configuration is unusable" in result.detail and proposals(seeded_db_path) == []


def test_a_failure_inside_is_reported_not_raised(seeded_db_path, monkeypatch):
    def boom(*args, **kwargs):
        raise RuntimeError("the database went away")

    monkeypatch.setattr(job, "detect_and_propose", boom)

    result = run(seeded_db_path)

    assert result.status == job.FAILED and "RuntimeError: the database went away" in result.detail


def test_a_risk_log_proposal_is_never_approved_by_the_system(seeded_db_path):
    run(seeded_db_path)

    assert all(p.status == PENDING and p.approver_id is None for p in proposals(seeded_db_path))


# --- when it runs -----------------------------------------------------------------------------------------------------------------------------


def test_it_runs_ten_minutes_after_the_morning_brief():
    assert risk_gaps.run_time(config(morning_brief_time=time(8, 0))) == time(8, 10)


def test_one_project_wide_job_on_the_first_channels_calendar_and_none_without_a_channel(seeded_db_path):
    scheduler = BackgroundScheduler()
    first, second = config(), config(channel_id="19:other@thread.tacv2", timezone="America/New_York")

    assert risk_gaps.add_risk_gap_job(scheduler, [], db_path=seeded_db_path) is None and scheduler.get_jobs() == []
    chosen = risk_gaps.add_risk_gap_job(scheduler, [(first, "one"), (second, "two")], db_path=seeded_db_path, gateway_kind="scripted")

    (only,) = scheduler.get_jobs()
    assert chosen is first and only.id == "pm:risk_gaps" and str(only.trigger.timezone) == "Asia/Colombo"
    assert only.kwargs["gateway_kind"] == "scripted" and "moment" in inspect.signature(only.func).parameters  # catch-up can tell it which moment to work for


def test_the_catch_up_counts_a_run_that_found_nothing_new_as_done_a_failure_as_not_and_can_make_up_a_late_one():
    class Result:
        def __init__(self, status):
            self.status = status

    done = [catch_up.succeeded("pm:risk_gaps", Result(s)) for s in (job.PROPOSED, job.NOTHING_NEW, job.SKIPPED_NON_WORKING_DAY)]

    assert done == [True, True, True] and catch_up.succeeded("pm:risk_gaps", Result(job.FAILED)) is False
    assert catch_up.hold(job.run_risk_gap_job) == {}  # it only proposes, so a late run needs no hold


# --- the scheduler script ---------------------------------------------------------------------------------------------------------------------


def schedule_lines(*args, **env):
    clean = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), "PM_RISK_GAPS": "", "PM_TRACKER_DELTA": "", "PM_CHANNEL_BRIEFS": "", "PM_WEEKLY_REPORT": "", **env}
    done = subprocess.run([sys.executable, "scripts/run_scheduler.py", "--print-schedule", *args], cwd=REPO, env=clean, capture_output=True, text=True, timeout=120, check=False)
    return done.stdout


def test_the_scheduler_shows_no_gap_job_unless_asked(tmp_path):
    channels = ["--channel-briefs", "p1-agent-test,teams-agent-test", "--db", str(tmp_path / "x.db")]

    without, with_flag = schedule_lines(*channels), schedule_lines("--risk-gaps", *channels)

    assert "risk_gaps" not in without and with_flag.count("risk_gaps") == 1 and "proposals only" in with_flag


def test_the_flag_can_also_be_set_in_the_environment_and_needs_a_channel(tmp_path):
    assert schedule_lines("--channel-briefs", "p1-agent-test", "--db", str(tmp_path / "x.db"), PM_RISK_GAPS="1").count("risk_gaps") == 1
    assert "--risk-gaps needs --channel-briefs" in schedule_lines("--risk-gaps", "--db", str(tmp_path / "x.db"))


def test_print_schedule_with_the_flag_writes_nothing(tmp_path):
    db = tmp_path / "x.db"

    schedule_lines("--risk-gaps", "--channel-briefs", "p1-agent-test", "--db", str(db))

    assert not db.exists()
