"""Removing the sample data from a P2 that reads a real tracker: only what did not come from the tracker goes, after a backup."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore

from pm import sample_cleanup
from pm.adapters.risk_log import Risk, RiskLogMock
from pm.adapters.tracker import TrackerMock
from pm.risklog.csv_store import COLUMNS, CsvRiskLog
from pm.state.snapshot import build_current_snapshot
from pm.state.store import save_snapshot

REPO = Path(__file__).resolve().parents[2]
WHEN = datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc).isoformat()


class RealTracker:
    """Stands in for Jira: its own tickets, none of them the sample's."""

    def list_items(self):
        class Ticket:
            def __init__(self, ref):
                self.id = ref

        return [Ticket("RSA-91"), Ticket("BA-1")]


@pytest.fixture()
def real(monkeypatch):
    monkeypatch.setattr(sample_cleanup, "tracker_kind", lambda: "jira")
    monkeypatch.setattr(sample_cleanup, "get_tracker", lambda db_path=None: RealTracker())
    monkeypatch.setenv("PM_APPROVER_IDS", "a.person")


def risk(number: int, related: str | None) -> Risk:
    return Risk(id=f"RISK-{number:03d}", title=f"risk {number}", description="d", severity="medium", status="open", related_item_id=related, opened_at="2026-09-01")


@pytest.fixture()
def project(seeded_db_path, tmp_path):
    save_snapshot(build_current_snapshot(seeded_db_path, taken_at=WHEN, tz_name="Asia/Colombo"), seeded_db_path)  # a sample snapshot
    log = tmp_path / "risks.csv"
    log.write_text(",".join(COLUMNS) + "\n")
    CsvRiskLog(log).replace_all([risk(1, "PM-023"), risk(2, None), risk(3, "RSA-91")])
    store = ProposalStore(seeded_db_path)
    for kind, payload, key in (
        ("channel_risk_entries", {}, "a"), ("risk_log_entry", {"item_id": "RSA-91"}, "b"), ("risk_log_entry", {"item_id": "PM-023"}, "c"),
    ):
        store.create(type=kind, payload=payload, original_model_output={}, source_refs=[], idempotency_key=key)
    return seeded_db_path, log, tmp_path


def count(db, table):
    return sqlite3.connect(db).execute(f"SELECT count(*) FROM {table}").fetchone()[0]


def do(project, approver="a.person"):
    db, log, tmp = project
    plan = sample_cleanup.make_plan(db, log)
    saved = sample_cleanup.apply(plan, db_path=db, risk_log_path=log, new_risk_log=tmp / "new.csv", backup_folder=tmp / "backups", approver=approver)
    return plan, saved


def test_the_plan_reads_only_and_says_what_stays_and_what_goes(project, real):
    db, log, _tmp = project
    before = (log.read_bytes(), count(db, "items"), count(db, "snapshots"))

    plan = sample_cleanup.make_plan(db, log)

    assert [r.id for r in plan.kept_risks] == ["RISK-003"] and [r.id for r in plan.removed_risks] == ["RISK-001", "RISK-002"]
    assert plan.rows["items"] > 0 and plan.rows["commits"] > 0 and plan.drop_snapshots
    assert sorted(kind for _id, kind, _about in plan.reject) == ["channel_risk_entries", "risk_log_entry"]
    assert (log.read_bytes(), count(db, "items"), count(db, "snapshots")) == before


def test_applying_removes_the_sample_keeps_the_real_risk_linked_and_backs_up_first(project, real):
    db, log, tmp = project
    old_log, items = log.read_bytes(), count(db, "items")

    _plan, saved = do(project)

    assert all(count(db, name) == 0 for name in ("items", "commits", "commitments", "sprints", "assignees"))
    (kept,) = RiskLogMock(db_path=db).list_risks()
    assert (kept.id, kept.related_item_id) == ("RISK-003", "RSA-91")  # the real ticket is still named after the sample items are gone
    assert [r.id for r in CsvRiskLog(tmp / "new.csv").list_risks()] == ["RISK-003"]
    assert log.read_bytes() == old_log  # the old file is not touched
    assert count(saved / "pm.db", "items") == items and (saved / "risks.csv").read_bytes() == old_log
    assert [p.payload.get("item_id") for p in ProposalStore(db).list_by_status(PENDING)] == ["RSA-91"]  # a real ticket's proposal still waits


def test_a_snapshot_with_real_tickets_keeps_them_and_loses_the_sample_parts(project, real):
    db, _log, _tmp = project
    payload = {"taken_at": "x", "items": [{"id": "BA-1"}], "commits": [{"sha": "s"}], "channel": {"channel_id": "c", "messages": [{"id": "m"}]}}
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO snapshots VALUES (?, ?)", ("2026-11-01T00:00:00+00:00", json.dumps(payload)))
    conn.commit()
    conn.close()

    do(project)

    (kept,) = sqlite3.connect(db).execute("SELECT payload FROM snapshots").fetchone()
    data = json.loads(kept)
    assert data["items"] == [{"id": "BA-1"}] and data["commits"] == [] and data["channel"]["messages"] == []


def test_it_refuses_with_the_sample_tracker(project, monkeypatch):
    db, log, _tmp = project
    monkeypatch.delenv("PM_TRACKER", raising=False)

    with pytest.raises(sample_cleanup.CleanupRefused, match="sample data is the project"):
        sample_cleanup.make_plan(db, log)


def test_it_refuses_when_the_tracker_gives_no_tickets(project, real, monkeypatch):
    db, log, _tmp = project

    class Empty:
        def list_items(self):
            return []

    monkeypatch.setattr(sample_cleanup, "get_tracker", lambda db_path=None: Empty())

    with pytest.raises(sample_cleanup.CleanupRefused, match="no tickets"):
        sample_cleanup.make_plan(db, log)


def test_someone_who_is_not_an_approver_changes_nothing(project, real):
    db, _log, tmp = project
    items = count(db, "items")

    with pytest.raises(sample_cleanup.CleanupRefused, match="not one of the approvers"):
        do(project, approver="somebody")

    assert count(db, "items") == items and not (tmp / "backups").exists() and not (tmp / "new.csv").exists()


def test_with_a_real_tracker_a_snapshot_reads_no_sample_commit_promise_or_message(seeded_db_path, monkeypatch):
    import pm.adapters.tracker_factory as factory

    sample = build_current_snapshot(seeded_db_path, taken_at=WHEN, tz_name="Asia/Colombo")
    assert sample.commits and sample.commitments and sample.channel.messages
    monkeypatch.setattr(factory, "tracker_kind", lambda: "jira")
    monkeypatch.setattr(factory, "get_tracker", lambda db_path=None: TrackerMock(db_path=seeded_db_path))

    real = build_current_snapshot(seeded_db_path, taken_at=WHEN, tz_name="Asia/Colombo")

    assert real.commits == [] and real.commitments == [] and real.channel.messages == []


def test_the_script_only_shows_unless_told_to_apply(project, real, monkeypatch, capsys):
    db, log, tmp = project
    spec = importlib.util.spec_from_file_location("remove_sample_script", REPO / "scripts" / "remove_sample_data.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    monkeypatch.setattr(script, "live_risk_log_path", lambda: log)
    monkeypatch.setattr(script, "tracker_kind", lambda: "jira")
    before = count(db, "items")

    code = script.main(["--db", str(db)], folder=tmp)

    out = capsys.readouterr().out
    assert code == 0 and "Nothing was changed" in out and "RISK-003  RSA-91" in out and count(db, "items") == before

    code = script.main(["--db", str(db), "--apply", "--as", "a.person"], folder=tmp)

    assert code == 0 and count(db, "items") == 0 and "PM_RISK_LOG_CSV=data/risk_log_jira.csv\n" in (tmp / ".env").read_text()
