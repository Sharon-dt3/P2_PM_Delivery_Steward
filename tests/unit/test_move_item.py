"""Changing one item's status by hand: checked, audited, and seen by the end-of-day delta.

The tracker the agent reports on has nobody working in it. This is the audited way an operator moves an item, so the delta and the weekly report have a real, timed
move to report. Every test here works on a throwaway database in a temp folder; none names the repository's data folder.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from datetime import datetime, time, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore

from pm.adapters.tracker import TrackerMock
from pm.jobs import tracker_delta_job as job
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.scheduling.config import ProjectScheduleConfig
from pm.tracker_admin import TrackerAdminRefused, move_status

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "move_item.py"


def load_script():
    spec = importlib.util.spec_from_file_location("move_item_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def an_item_in(db, status):
    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT id FROM items WHERE status = ? ORDER BY id LIMIT 1", (status,)).fetchone()[0]
    finally:
        conn.close()


def counts(db):
    conn = sqlite3.connect(db)
    try:
        return tuple(conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("item_transitions", "audit"))
    finally:
        conn.close()


def test_a_move_is_a_real_transition_with_the_new_status_and_an_audit_entry(seeded_db_path):
    item = an_item_in(seeded_db_path, "in_progress")

    change = move_status(seeded_db_path, item, "in_review", by="sharon")

    tracker = TrackerMock(db_path=seeded_db_path)
    assert tracker.get_item(item).status == "in_review" and (change.from_status, change.to_status) == ("in_progress", "in_review")
    last = tracker.list_transitions(item)[-1]
    assert (last.from_status, last.to_status, last.changed_at) == ("in_progress", "in_review", change.changed_at)
    conn = sqlite3.connect(seeded_db_path)
    actor, action, details = conn.execute("SELECT actor, action, details FROM audit WHERE entity_id = ? ORDER BY id DESC LIMIT 1", (item,)).fetchone()
    conn.close()
    assert (actor, action, json.loads(details)) == ("sharon", "item.status_changed", {"from": "in_progress", "to": "in_review"})


def test_blocked_since_is_set_when_an_item_becomes_blocked_and_cleared_when_it_stops_being(seeded_db_path):
    item = an_item_in(seeded_db_path, "in_progress")

    move_status(seeded_db_path, item, "blocked")
    assert TrackerMock(db_path=seeded_db_path).get_item(item).blocked_since is not None

    move_status(seeded_db_path, item, "in_progress")
    assert TrackerMock(db_path=seeded_db_path).get_item(item).blocked_since is None


@pytest.mark.parametrize(("item", "status", "why"), [
    ("PM-999", "done", "there is no item"),
    ("PM-013", "finished", "is not a status the tracker uses"),
    ("PM-013", "waiting_on_vendor", "is not a status the tracker uses"),
])
def test_a_bad_item_or_status_is_refused_and_changes_nothing(seeded_db_path, item, status, why):
    before = counts(seeded_db_path)

    with pytest.raises(TrackerAdminRefused, match=why):
        move_status(seeded_db_path, item, status)

    assert counts(seeded_db_path) == before


def test_moving_an_item_to_the_status_it_already_has_is_refused_and_changes_nothing(seeded_db_path):
    item = an_item_in(seeded_db_path, "done")
    before = counts(seeded_db_path)

    with pytest.raises(TrackerAdminRefused, match="already done"):
        move_status(seeded_db_path, item, "done")

    assert counts(seeded_db_path) == before


def test_a_move_by_hand_is_what_the_end_of_day_delta_reports_for_that_day(seeded_db_path):
    """The whole chain: an operator moves an item; that evening's delta says so, citing the item."""
    item = an_item_in(seeded_db_path, "in_progress")
    move_status(seeded_db_path, item, "done", by="sharon")
    conn = sqlite3.connect(seeded_db_path)  # fix the move's time so the test does not depend on the clock
    conn.execute("UPDATE item_transitions SET changed_at = '2026-09-17T06:00:00+00:00' WHERE id = (SELECT MAX(id) FROM item_transitions)")
    conn.commit()
    conn.close()
    cfg = ProjectScheduleConfig(channel_id="19:real@thread.tacv2", timezone="Asia/Colombo", working_days=["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
                                morning_brief_time=time(8, 0), end_of_day_time=time(17, 45))

    result = job.run_tracker_delta_job(cfg, "real", ScriptedSummaryGateway(), moment=datetime(2026, 9, 17, 11, 30, tzinfo=timezone.utc), db_path=seeded_db_path)

    assert result.status == job.SUMMARISED and item in result.changed_items
    (proposal,) = ProposalStore(seeded_db_path).list_by_status(PENDING)
    assert f"{item} moved from in_progress to done" in proposal.payload["content"]


# --- the command ---------------------------------------------------------------------------------------------------------------------------


def test_the_command_moves_an_item_and_says_so(seeded_db_path, capsys):
    item = an_item_in(seeded_db_path, "in_progress")

    code = load_script().main(["--id", item, "--to", "in_review", "--by", "sharon", "--db", str(seeded_db_path)])

    assert code == 0 and f"moved {item}: in_progress -> in_review" in capsys.readouterr().out
    assert TrackerMock(db_path=seeded_db_path).get_item(item).status == "in_review"


def test_a_dry_run_runs_every_check_and_leaves_the_database_exactly_as_it_was(seeded_db_path, capsys):
    item = an_item_in(seeded_db_path, "in_progress")
    before = seeded_db_path.read_bytes()

    code = load_script().main(["--id", item, "--to", "done", "--db", str(seeded_db_path), "--dry-run"])

    assert code == 0 and "dry run, nothing changed: would move" in capsys.readouterr().out
    assert seeded_db_path.read_bytes() == before


def test_the_command_says_why_it_did_not_move_something_and_exits_non_zero(seeded_db_path, capsys):
    code = load_script().main(["--id", "PM-999", "--to", "done", "--db", str(seeded_db_path)])

    assert code == 1 and "not done: there is no item" in capsys.readouterr().out


def test_a_dry_run_on_a_database_that_is_not_there_says_so_and_creates_nothing(tmp_path, capsys):
    missing = tmp_path / "nope.db"

    code = load_script().main(["--id", "PM-013", "--to", "done", "--db", str(missing), "--dry-run"])

    assert code == 1 and "there is no database" in capsys.readouterr().out and not missing.exists()


def test_help_describes_the_command_and_moves_nothing(capsys):
    with pytest.raises(SystemExit) as stop:
        load_script().main(["--help"])

    assert stop.value.code == 0 and "Change one tracker item's status by hand" in capsys.readouterr().out
