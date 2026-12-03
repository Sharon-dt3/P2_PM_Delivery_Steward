"""The morning brief reports the tracker: the work items of the sprint running that day, before what the chat said (or alone, for a second P2).

What it must never do is carry the seeded sample project's commits, promises or unrelated risks into a real channel, list a whole tracker, or lose the
chat's part because the tracker is down.
"""

from __future__ import annotations

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore
from test_channel_brief import (
    CHANNEL,
    NAME,
    evidence,
    make_config,
    outcomes,
    p1,
)

from pm.adapters.risk_log import Risk
from pm.approval import service
from pm.approval.proposals import BRIEF_PROPOSAL_TYPE
from pm.channelbrief import tracker_render
from pm.channelbrief import tracker_section as section_module
from pm.channelbrief.facts import EVENING, MORNING
from pm.channelbrief.tracker_section import NoTrackerBrief, in_hand, tracker_snapshot
from pm.jobs import channel_brief_job as job
from pm.state.snapshot import build_current_snapshot

__all__ = ["outcomes", "p1"]  # fixtures borrowed from the channel brief's own tests

REPO = Path(__file__).resolve().parents[2]
MOMENT = datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc)  # 08:00 on a Wednesday in Colombo, inside a seeded sprint
BETWEEN_SPRINTS = datetime(2031, 1, 1, 2, 30, tzinfo=timezone.utc)
TZ = "Asia/Colombo"


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("TEAMS_PUBLISHER_LOG_PATH", str(tmp_path / "log.jsonl"))
    for name in ("PM_MORNING_FROM_TRACKER", "PM_MORNING_BRIEF_PROJECTS", "PM_CHANNEL_BRIEF_LABEL", "PM_MESSAGE_LABEL", "PM_AUTO_APPROVE"):
        monkeypatch.delenv(name, raising=False)


def run(db, outcomes, p1, *, moment=MOMENT, kind=MORNING, config=None, **options):
    return job.run_channel_brief_job(
        config or make_config(), NAME, kind, moment=moment, db_path=db, outcomes_dir=outcomes.root, directory=p1, policy=service.ApprovalPolicy(),
        tracker=True, **options,
    )


def proposal_of(db, result):
    return ProposalStore(db).get(result.proposal_id)


# --- what is in the tracker part ---------------------------------------------------------------------------------------------------------------


def test_only_the_running_sprints_items_and_their_owners_are_shown(seeded_db_path):
    whole = build_current_snapshot(seeded_db_path, taken_at=MOMENT.isoformat(), tz_name=TZ)

    shown = tracker_snapshot(MOMENT, TZ, db_path=seeded_db_path)

    running = {s.id for s in whole.sprints if s.start_date <= "2026-09-16" <= s.end_date}
    assert shown.items and len(shown.items) < len(whole.items)
    assert all(item.sprint_id in running or item.status == "blocked" for item in shown.items)
    assert {s.id for s in shown.sprints} <= running
    assert {p.id for p in shown.roster} <= {item.assignee_id for item in shown.items}


def test_no_commit_promise_or_chat_message_is_read(seeded_db_path):
    whole = build_current_snapshot(seeded_db_path, taken_at=MOMENT.isoformat(), tz_name=TZ)
    assert whole.commits and whole.commitments  # the database does hold the sample ones

    shown = tracker_snapshot(MOMENT, TZ, db_path=seeded_db_path)

    assert shown.commits == [] and shown.commitments == [] and shown.channel.messages == []


def test_a_risk_is_shown_only_when_it_is_about_an_item_that_is_shown(seeded_db_path):
    snapshot = build_current_snapshot(seeded_db_path, taken_at=MOMENT.isoformat(), tz_name=TZ)
    inside = in_hand(snapshot, frozenset()).items[0].id

    def risk(number: str, related: str | None) -> Risk:
        return Risk(id=f"RISK-{number}", title="t", description="d", severity="low", status="open", related_item_id=related, opened_at="2026-09-01")

    shown = in_hand(snapshot.model_copy(update={"risks": [risk("901", inside), risk("902", None), risk("903", "ZZZ-1")]}), frozenset())

    assert [r.id for r in shown.risks] == ["RISK-901"]


def test_it_can_be_narrowed_to_named_projects(seeded_db_path):
    snapshot = build_current_snapshot(seeded_db_path, taken_at=MOMENT.isoformat(), tz_name=TZ)

    assert in_hand(snapshot, frozenset({"PM"})).items
    with pytest.raises(NoTrackerBrief, match="no sprint is running on 2026-09-16 in ZZZ"):
        in_hand(snapshot, frozenset({"ZZZ"}))


def test_with_no_sprint_running_it_says_so_instead_of_listing_everything(seeded_db_path):
    with pytest.raises(NoTrackerBrief, match="no sprint is running on 2031-01-01"):
        tracker_snapshot(BETWEEN_SPRINTS, TZ, db_path=seeded_db_path)


# --- the brief --------------------------------------------------------------------------------------------------------------------------------


def test_the_tracker_comes_first_then_the_chat_as_one_proposal(seeded_db_path, outcomes, p1):
    outcomes("2026-09-15", blockers=[evidence("m1", "A real blocker.")])

    result = run(seeded_db_path, outcomes, p1)

    message = result.message
    assert result.status == job.PROPOSED_FROM_RECORD, result.detail
    assert message.index("**From the sample tracker**") < message.index("**From the team chat**") < message.index("A real blocker.")
    assert "Committed:" not in message and "Commits with no item reference" not in message
    proposal = proposal_of(seeded_db_path, result)
    assert proposal.type == BRIEF_PROPOSAL_TYPE and proposal.status == PENDING and proposal.payload["source"] == "tracker+channel_record"
    assert proposal.payload["content"] == message and proposal.payload["record_date"] == "2026-09-15"
    assert len(ProposalStore(seeded_db_path).list_by_status(PENDING)) >= 1


def test_a_second_run_finds_the_first_proposal(seeded_db_path, outcomes, p1):
    first, second = run(seeded_db_path, outcomes, p1), run(seeded_db_path, outcomes, p1)

    assert second.proposal_id == first.proposal_id and second.delivery_status == "already_proposed"


def test_with_nothing_in_the_chat_the_tracker_part_still_goes_out_and_says_so(seeded_db_path, outcomes, p1):
    result = run(seeded_db_path, outcomes, p1)

    assert result.status == job.PROPOSED_FROM_RECORD and "**From the team chat**\n\nNothing to report:" in result.message
    assert proposal_of(seeded_db_path, result).payload["source"] == "tracker"


def test_a_tracker_that_cannot_be_read_does_not_cost_the_chat_part_and_no_error_text_is_posted(seeded_db_path, outcomes, p1, monkeypatch):
    outcomes("2026-09-15", blockers=[evidence("m1", "A real blocker.")])

    def down(*_args, **_kwargs):
        raise ConnectionError("https://secret.example/api refused the token")

    monkeypatch.setattr(section_module, "build_snapshot", down)

    result = run(seeded_db_path, outcomes, p1)

    assert "Not available this morning: the sample tracker could not be read." in result.message and "A real blocker." in result.message
    assert "secret.example" not in result.message


def test_with_neither_part_nothing_is_proposed(seeded_db_path, outcomes, p1):
    result = run(seeded_db_path, outcomes, p1, moment=BETWEEN_SPRINTS)

    assert result.status == job.NO_DATA and "no sprint is running" in result.detail and result.proposal_id is None


def test_without_the_chat_the_brief_is_the_tracker_alone_and_carries_the_label(seeded_db_path, outcomes, p1):
    outcomes("2026-09-15", blockers=[evidence("m1", "A real blocker.")])
    labelled = make_config().model_copy(update={"message_label": "[Azure DevOps] "})

    result = run(seeded_db_path, outcomes, p1, config=labelled, chat=False)

    assert result.message.startswith("[Azure DevOps] Morning brief — 2026-09-16")
    assert "team chat" not in result.message and "A real blocker." not in result.message and result.batches == ""
    assert proposal_of(seeded_db_path, result).payload["target_channel"] == CHANNEL


def test_the_evening_summary_is_not_changed(seeded_db_path, outcomes, p1):
    outcomes("2026-09-16", decisions=[evidence("m1", "We agreed.")])

    result = run(seeded_db_path, outcomes, p1, kind=EVENING, moment=datetime(2026, 9, 16, 12, 30, tzinfo=timezone.utc))

    assert result.message.startswith("End-of-day summary") and "From the sample tracker" not in result.message


def test_each_ticket_has_its_own_line_and_a_persons_name_is_said_once(seeded_db_path, outcomes, p1):
    shown = tracker_snapshot(MOMENT, TZ, db_path=seeded_db_path)

    result = run(seeded_db_path, outcomes, p1)

    lines = result.message.splitlines()
    for item in shown.items:
        if item.status != "done" or item.assignee_id:
            assert sum(line.startswith(f"- {item.id}: ") for line in lines) <= 1
    held = [item for item in shown.items if item.assignee_id and item.status in ("in_progress", "backlog", "in_review")]
    assert held and all(any(line.startswith(f"- {item.id}: ") for line in lines) for item in held)
    for person in shown.roster:
        assert sum(person.display_name in line for line in lines if line.startswith("## ")) == 1
        assert not any(person.display_name in line for line in lines if line.startswith("- "))


def test_a_long_list_is_cut_and_says_how_many_more(monkeypatch, seeded_db_path, outcomes, p1):
    monkeypatch.setattr(tracker_render, "LINES_PER_LIST", 1)

    result = run(seeded_db_path, outcomes, p1)

    assert "- and " in result.message and " more" in result.message


def test_the_same_facts_make_the_same_message_and_every_line_has_its_evidence(seeded_db_path, outcomes, p1):
    first = run(seeded_db_path, outcomes, p1)
    proposal = proposal_of(seeded_db_path, first)

    again = run(seeded_db_path, outcomes, p1, dry_run=True)

    assert again.message == first.message
    assert proposal.original_model_output["dropped"] == {} and proposal.original_model_output["lines"]
    assert all(line["reference_id"] for line in proposal.original_model_output["lines"])


# --- the scheduler ----------------------------------------------------------------------------------------------------------------------------


def schedule(tmp_path, *args) -> str:
    unset = {name: "" for name in ("PM_TRACKER_DELTA", "PM_TRACKER_ONLY", "PM_CHANNEL_BRIEFS", "PM_WEEKLY_REPORT", "PM_RISK_GAPS", "PM_MORNING_FROM_TRACKER")}
    done = subprocess.run(
        [sys.executable, "scripts/run_scheduler.py", "--print-schedule", "--db", str(tmp_path / "x.db"), *args],
        cwd=REPO, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), **unset}, capture_output=True, text=True, timeout=120, check=False,
    )
    return done.stdout


def test_a_second_p2_gets_a_morning_job_from_the_tracker_only_when_asked(tmp_path):
    base = ("--tracker-only", "--channel-briefs", "p1-agent-test")

    without, with_flag = schedule(tmp_path, *base), schedule(tmp_path, *base, "--tracker-morning")

    assert "channel_morning" not in without
    assert "channel_morning" in with_flag and "(from the tracker)" in with_flag and "channel_evening" not in with_flag


def test_the_first_p2_keeps_both_briefs_and_says_the_morning_one_reports_the_tracker(tmp_path):
    out = schedule(tmp_path, "--tracker-morning", "--channel-briefs", "p1-agent-test")

    assert "channel_morning" in out and "channel_evening" in out and "reports the tracker first, then the chat" in out


def test_the_flag_without_channels_says_so(tmp_path):
    assert "--tracker-morning needs --channel-briefs" in schedule(tmp_path, "--tracker-morning")
