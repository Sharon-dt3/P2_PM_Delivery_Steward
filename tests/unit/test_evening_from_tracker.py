"""The end-of-day summary reports what changed in the tracker today, then the chat, as one message in place of two."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore
from test_channel_brief import NAME, evidence, make_config, outcomes, p1

from pm.approval import service
from pm.approval.proposals import EOD_PROPOSAL_TYPE
from pm.channelbrief import tracker_section as section_module
from pm.channelbrief.facts import EVENING
from pm.jobs import channel_brief_job as job

__all__ = ["outcomes", "p1"]  # fixtures borrowed from the channel brief's own tests

REPO = Path(__file__).resolve().parents[2]
WITH_A_CHANGE = datetime(2026, 9, 16, 12, 15, tzinfo=timezone.utc)  # 17:45 on a Wednesday in Colombo: the seed has PM-016 finished that morning
QUIET = datetime(2026, 9, 17, 12, 15, tzinfo=timezone.utc)  # the next day: a sprint is running and nothing in it moves


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("TEAMS_PUBLISHER_LOG_PATH", str(tmp_path / "log.jsonl"))
    for name in ("PM_MORNING_FROM_TRACKER", "PM_EVENING_FROM_TRACKER", "PM_MORNING_BRIEF_PROJECTS", "PM_CHANNEL_BRIEF_LABEL", "PM_AUTO_APPROVE"):
        monkeypatch.delenv(name, raising=False)


def run(db, outcomes, p1, *, moment=WITH_A_CHANGE, **options):
    return job.run_channel_brief_job(
        make_config(), NAME, EVENING, moment=moment, db_path=db, outcomes_dir=outcomes.root, directory=p1, policy=service.ApprovalPolicy(),
        tracker=True, **options,
    )


def section(message: str, heading: str) -> list[str]:
    after = message.split(f"## {heading} (")[1]
    return [line for line in after.split("\n\n")[0].splitlines()[1:]]


def test_what_changed_today_comes_first_then_the_chat_as_one_end_of_day_proposal(seeded_db_path, outcomes, p1):
    outcomes("2026-09-16", decisions=[evidence("m1", "We agreed to ship on Friday.")])

    result = run(seeded_db_path, outcomes, p1)

    message = result.message
    assert result.status == job.PROPOSED_FROM_RECORD, result.detail
    assert message.startswith("End-of-day summary — 2026-09-16")
    assert message.index("**From the sample tracker**") < message.index("What changed since 08:00") < message.index("**From the team chat**")
    shipped = [line for line in section(message, "Shipped") if line.startswith("- PM-016: ")]
    assert shipped and "done" in shipped[0] and "(in_progress to done)" not in shipped[0]
    assert "other open items in this work did not change." in message
    proposal = ProposalStore(seeded_db_path).get(result.proposal_id)
    assert proposal.type == EOD_PROPOSAL_TYPE and proposal.status == PENDING and proposal.payload["source"] == "tracker+channel_record"
    assert any(line["reference_id"] == "PM-016" for line in proposal.original_model_output["lines"])


def test_every_change_section_is_there_and_an_empty_one_says_so(seeded_db_path, outcomes, p1):
    result = run(seeded_db_path, outcomes, p1)

    for heading in ("Shipped", "Newly blocked", "Moved, still open", "Other changes"):
        assert section(result.message, heading), heading
    assert "- none recorded" in result.message


def test_a_summary_still_to_come_holds_the_brief_back_even_when_the_tracker_has_news(seeded_db_path, outcomes, p1):
    outcomes("2026-09-15", updates=[evidence("m1", "Yesterday.")])

    held = run(seeded_db_path, outcomes, p1, hold_for_record=True)

    assert held.status == job.NO_DATA and held.record_code == job.RECORD_NOT_WRITTEN_YET and held.proposal_id is None
    assert ProposalStore(seeded_db_path).list_by_status(PENDING) == []

    outcomes("2026-09-16", decisions=[evidence("m2", "We agreed.")])
    made = run(seeded_db_path, outcomes, p1, hold_for_record=True)

    assert made.status == job.PROPOSED_FROM_RECORD and "We agreed." in made.message


def test_a_day_with_no_change_still_goes_out_when_the_chat_has_a_record(seeded_db_path, outcomes, p1):
    outcomes("2026-09-17", updates=[evidence("m1", "Wrote the notes.")])

    result = run(seeded_db_path, outcomes, p1, moment=QUIET)

    assert result.status == job.PROPOSED_FROM_RECORD and section(result.message, "Shipped") == ["- none recorded"] and "Wrote the notes." in result.message


def test_with_no_change_and_no_record_nothing_is_posted(seeded_db_path, outcomes, p1):
    result = run(seeded_db_path, outcomes, p1, moment=QUIET)

    assert result.status == job.NO_DATA and "nothing changed in the tracker" in result.detail and result.proposal_id is None
    assert result.skip_reason == "nothing to report: there is no work summary for 2026-09-17; nothing new in the sample tracker"


def test_an_empty_evening_with_a_tracker_that_cannot_be_read_is_a_failure_not_a_skip(seeded_db_path, outcomes, p1, monkeypatch):
    def down(*_args, **_kwargs):
        raise ConnectionError("no network")

    monkeypatch.setattr(section_module, "build_snapshot", down)

    result = run(seeded_db_path, outcomes, p1, moment=QUIET)

    assert result.status == job.NO_DATA and result.skip_reason == ""


def test_a_tracker_that_cannot_be_read_does_not_cost_the_chat_part(seeded_db_path, outcomes, p1, monkeypatch):
    outcomes("2026-09-16", decisions=[evidence("m1", "We agreed.")])

    def down(*_args, **_kwargs):
        raise ConnectionError("https://secret.example/api refused the token")

    monkeypatch.setattr(section_module, "build_snapshot", down)

    result = run(seeded_db_path, outcomes, p1)

    assert "Not available: the sample tracker could not be read." in result.message and "We agreed." in result.message
    assert "secret.example" not in result.message


def schedule(tmp_path, *args) -> str:
    unset = {name: "" for name in ("PM_TRACKER_DELTA", "PM_TRACKER_ONLY", "PM_CHANNEL_BRIEFS", "PM_WEEKLY_REPORT", "PM_RISK_GAPS",
                                   "PM_MORNING_FROM_TRACKER", "PM_EVENING_FROM_TRACKER")}
    done = subprocess.run(
        [sys.executable, "scripts/run_scheduler.py", "--print-schedule", "--db", str(tmp_path / "x.db"), "--channel-briefs", "p1-agent-test", *args],
        cwd=REPO, env={"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), **unset}, capture_output=True, text=True, timeout=120, check=False,
    )
    return done.stdout


def test_the_evening_switch_replaces_the_separate_tracker_changes_post(tmp_path):
    before, after = schedule(tmp_path, "--tracker-delta"), schedule(tmp_path, "--tracker-delta", "--tracker-evening")

    assert "tracker_delta  " in before and "tracker_delta  " not in after
    assert "no separate post is scheduled" in after and "reports the day's tracker changes first, then the chat" in after


def test_a_second_p2_gets_an_evening_summary_only_when_the_tracker_is_in_it(tmp_path):
    without, with_it = schedule(tmp_path, "--tracker-only"), schedule(tmp_path, "--tracker-only", "--tracker-evening")

    assert "channel_evening" not in without
    assert "channel_evening" in with_it and "(the tracker, then the chat)" in with_it


# ---- what is different since the last summary: removed, new and handed over tickets, and changes made overnight


def change(db, *statements):
    conn = sqlite3.connect(db)
    for sql, values in statements:
        conn.execute(sql, values)
    conn.commit()
    conn.close()


def overnight(db):
    """Between the 16th's summary and the 17th's morning: one ticket goes, one arrives, one changes hands, one is finished."""
    conn = sqlite3.connect(db)
    removed, handed, finished = [r[0] for r in conn.execute("SELECT id FROM items WHERE status != 'done' ORDER BY id LIMIT 3")]
    before = conn.execute("SELECT status, assignee_id FROM items WHERE id = ?", (finished,)).fetchone()[0]
    owner, sprint = conn.execute("SELECT assignee_id, sprint_id FROM items WHERE id = ?", (handed,)).fetchone()
    other = conn.execute("SELECT id FROM assignees WHERE id != ? ORDER BY id LIMIT 1", (owner or "",)).fetchone()[0]
    conn.close()
    night = "2026-09-16T18:00:00+00:00"  # 23:30 in Colombo: after that day's summary, before the next morning
    change(
        db,
        ("DELETE FROM item_comments WHERE item_id = ?", (removed,)),
        ("DELETE FROM item_transitions WHERE item_id = ?", (removed,)),
        ("DELETE FROM items WHERE id = ?", (removed,)),
        ("INSERT INTO items (id, title, status, sprint_id, assignee_id, created_at) VALUES ('PM-900', 'Brand new', 'backlog', ?, NULL, '2026-09-17')", (sprint,)),
        ("UPDATE items SET assignee_id = ? WHERE id = ?", (other, handed)),
        ("UPDATE items SET status = 'done' WHERE id = ?", (finished,)),
        ("INSERT INTO item_transitions (item_id, from_status, to_status, changed_at) VALUES (?, ?, 'done', ?)", (finished, before, night)),
    )
    return removed, handed, finished


def test_removed_new_handed_over_and_overnight_changes_are_listed_against_the_last_summary(seeded_db_path, outcomes, p1):
    run(seeded_db_path, outcomes, p1)
    removed, handed, finished = overnight(seeded_db_path)

    message = run(seeded_db_path, outcomes, p1, moment=QUIET).message

    assert "What changed since the last summary (16 Sep 17:45)." in message
    other = "\n".join(section(message, "Other changes"))
    assert f"{removed}: " in other and "no longer in the tracker" in other
    assert "PM-900: Brand new (new, now " in other
    assert f"{handed}: " in other and "handed over" in other
    assert any(line.startswith(f"- {finished}: ") for line in section(message, "Shipped"))


def test_the_first_summary_compares_with_the_morning_as_before(seeded_db_path, outcomes, p1):
    assert "What changed since 08:00." in run(seeded_db_path, outcomes, p1).message


def test_a_second_run_the_same_day_still_compares_with_the_day_before(seeded_db_path, outcomes, p1):
    run(seeded_db_path, outcomes, p1)
    removed, _, _ = overnight(seeded_db_path)
    outcomes("2026-09-17", updates=[evidence("m1", "Wrote the notes.")])
    run(seeded_db_path, outcomes, p1, moment=QUIET)

    again = run(seeded_db_path, outcomes, p1, moment=QUIET, dry_run=True)

    assert "since the last summary (16 Sep 17:45)" in again.message and removed in again.message


def test_a_dry_run_keeps_nothing_to_compare_with(seeded_db_path, outcomes, p1):
    run(seeded_db_path, outcomes, p1, dry_run=True)

    assert not list(Path(seeded_db_path).parent.glob("evening_seen/*.json"))


def test_a_tracker_that_suddenly_returns_nothing_is_not_reported_as_everything_removed(seeded_db_path, outcomes, p1):
    run(seeded_db_path, outcomes, p1)
    change(seeded_db_path, ("DELETE FROM item_comments", ()), ("DELETE FROM item_transitions", ()), ("DELETE FROM items", ()))

    result = run(seeded_db_path, outcomes, p1, moment=QUIET)

    assert "no longer in the tracker" not in (result.message or "")
