"""Closing a risk-log entry when its item is no longer blocked: asked, never done unasked; and a new block after a closed one is proposed again.

The seeded sample project on a temporary database, with a per-test copy of the risk log (conftest). PM-023 is blocked since 2026-09-10 and logged as RISK-001;
PM-014 is blocked since 2026-09-14 and has no entry.
"""

from __future__ import annotations

from datetime import datetime, time, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import APPLIED, PENDING, REJECTED, ProposalStore

from pm.adapters.risk_log import RiskLogMock
from pm.approval import cards, service
from pm.approval.audit import audit_trail, describe
from pm.jobs import risk_gap_job as job
from pm.risk.closing import RISK_CLOSE_PROPOSAL_TYPE
from pm.risk.proposals import RISK_PROPOSAL_TYPE
from pm.risklog.csv_store import CsvRiskLog
from pm.scheduling.config import ProjectScheduleConfig
from pm.storage.db import get_connection

DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
CONFIG = ProjectScheduleConfig(
    channel_id="19:real@thread.tacv2", timezone="Asia/Colombo", working_days=DAYS, morning_brief_time=time(8, 0), end_of_day_time=time(17, 45),
)
POLICY = service.ApprovalPolicy(approver_ids=frozenset({"lead"}), auto_approve=True, auto_approve_requires_first_human=False)


@pytest.fixture(autouse=True)
def _older_than_a_day_is_enough(monkeypatch):
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "0")
    monkeypatch.delenv("PM_RISK_PROMOTION_CONFIG", raising=False)


def at(day: int) -> datetime:
    return datetime(2026, 9, day, 12, 0, tzinfo=timezone.utc)


def run(db: Path, day: int = 18):
    return job.run_risk_gap_job(CONFIG, "scripted", moment=at(day), db_path=db)


def move(db: Path, item_id: str, to: str, day: int) -> None:
    conn = get_connection(db)
    try:
        was = conn.execute("SELECT status FROM items WHERE id = ?", (item_id,)).fetchone()[0]
        conn.execute("UPDATE items SET status = ?, blocked_since = ? WHERE id = ?", (to, f"2026-09-{day:02d}" if to == "blocked" else None, item_id))
        conn.execute("INSERT INTO item_transitions (item_id, from_status, to_status, changed_at) VALUES (?, ?, ?, ?)",
                     (item_id, was, to, f"2026-09-{day:02d}T06:00:00+00:00"))
        conn.commit()
    finally:
        conn.close()


def of_type(db: Path, kind: str, status: str = PENDING):
    return [p for p in ProposalStore(db).list_by_status(status) if p.type == kind]


def closing(db: Path, status: str = PENDING):
    return of_type(db, RISK_CLOSE_PROPOSAL_TYPE, status)


def entry(risk_id: str):
    return CsvRiskLog().get_risk(risk_id)


def approve(db: Path, proposal_id: str):
    return service.approve_and_send(proposal_id, approver_id="lead", policy=POLICY, db_path=db)


def reject(db: Path, proposal_id: str):
    return service.reject(proposal_id, approver_id="lead", policy=POLICY, db_path=db)


# --- asking ---------------------------------------------------------------------------------------------------------------------------------


def test_an_entry_whose_item_left_blocked_is_asked_about_once_and_nothing_is_written(seeded_db_path):
    move(seeded_db_path, "PM-023", "in_progress", 16)

    first, second = run(seeded_db_path), run(seeded_db_path)

    assert first.status == job.PROPOSED and first.closing == ["RISK-001"] and second.closing == []
    [proposal] = closing(seeded_db_path)
    assert proposal.payload["item_id"] == "PM-023" and "Close RISK-001?" in proposal.payload["content"]
    assert 'It left blocked on 2026-09-16; its status is now "in progress".' in proposal.payload["content"]
    assert entry("RISK-001").status == "open"
    [pending] = [p for p in service.list_pending_approvals(db_path=seeded_db_path) if p.type == RISK_CLOSE_PROPOSAL_TYPE]
    assert pending.summary == "Close RISK-001? PM-023 is no longer blocked"


def test_a_blocked_item_is_not_asked_about(seeded_db_path):
    result = run(seeded_db_path)

    assert result.closing == [] and closing(seeded_db_path) == []


def test_an_entry_about_an_item_that_has_not_left_blocked_since_it_was_opened_is_not_asked_about(seeded_db_path):
    move(seeded_db_path, "PM-023", "in_progress", 16)
    CsvRiskLog().update_risk("RISK-001", entry("RISK-001").model_copy(update={"opened_at": "2026-09-17"}))  # raised after the block ended: about something else

    assert run(seeded_db_path).closing == []


def test_an_item_whose_status_is_not_recognised_is_not_asked_about(seeded_db_path):
    move(seeded_db_path, "PM-023", "waiting_on_vendor", 16)

    assert run(seeded_db_path).closing == []


def test_an_entry_already_closed_in_the_log_is_not_asked_about(seeded_db_path):
    move(seeded_db_path, "PM-023", "done", 16)
    CsvRiskLog().update_risk("RISK-001", entry("RISK-001").model_copy(update={"status": "closed"}))  # by hand: the database's copy still says open

    assert run(seeded_db_path).closing == []


# --- deciding -------------------------------------------------------------------------------------------------------------------------------


def asked(db: Path):
    move(db, "PM-023", "done", 16)
    run(db)
    [proposal] = closing(db)
    return proposal


def test_approving_marks_the_entry_closed_and_changes_nothing_else(seeded_db_path):
    before = CsvRiskLog().list_risks()
    proposal = asked(seeded_db_path)

    result = approve(seeded_db_path, proposal.id)

    assert (result.outcome, result.detail) == (service.APPLIED_OUTCOME, "closed RISK-001 in the risk log")
    assert CsvRiskLog().list_risks() == [r.model_copy(update={"status": "closed"}) if r.id == "RISK-001" else r for r in before]
    assert {r.id: r.status for r in RiskLogMock(seeded_db_path).list_risks()}["RISK-001"] == "closed"  # what the briefs read
    assert [p.id for p in closing(seeded_db_path, APPLIED)] == [proposal.id]
    trail = audit_trail(proposal.id, db_path=seeded_db_path)
    assert "Closed RISK-001 in the risk log at" in describe(trail)
    assert "Closed in the risk log" in str(cards.decision_card(trail))


def test_it_is_never_approved_automatically(seeded_db_path):
    proposal = asked(seeded_db_path)

    result = service.auto_approve_and_send(proposal.id, policy=POLICY, db_path=seeded_db_path)

    assert result.outcome == service.HELD and entry("RISK-001").status == "open"


def test_an_item_blocked_again_before_the_decision_keeps_its_entry_open(seeded_db_path):
    proposal = asked(seeded_db_path)
    move(seeded_db_path, "PM-023", "blocked", 17)

    result = approve(seeded_db_path, proposal.id)

    assert result.outcome == service.REFUSED and result.detail == "PM-023 is blocked again, so RISK-001 stays open"
    assert entry("RISK-001").status == "open" and [p.id for p in closing(seeded_db_path)] == [proposal.id]


def test_an_entry_closed_by_hand_before_the_decision_is_refused(seeded_db_path):
    proposal = asked(seeded_db_path)
    CsvRiskLog().update_risk("RISK-001", entry("RISK-001").model_copy(update={"status": "mitigated"}))

    result = approve(seeded_db_path, proposal.id)

    assert result.outcome == service.REFUSED and "already mitigated" in result.detail and entry("RISK-001").status == "mitigated"


def test_a_closing_proposal_cannot_be_edited(seeded_db_path):
    proposal = asked(seeded_db_path)

    result = service.approve_and_send(proposal.id, approver_id="lead", edited_content="Close everything", policy=POLICY, db_path=seeded_db_path)

    assert result.outcome == service.REFUSED and entry("RISK-001").status == "open"


def test_a_rejected_question_is_not_repeated_until_the_item_is_blocked_and_unblocked_again(seeded_db_path):
    proposal = asked(seeded_db_path)
    reject(seeded_db_path, proposal.id)

    assert run(seeded_db_path, 19).closing == [] and entry("RISK-001").status == "open"

    move(seeded_db_path, "PM-023", "blocked", 19)
    move(seeded_db_path, "PM-023", "in_progress", 20)

    assert run(seeded_db_path, 20).closing == ["RISK-001"]
    assert [p.id for p in closing(seeded_db_path, REJECTED)] == [proposal.id] and len(closing(seeded_db_path)) == 1


def test_the_card_asks_for_approve_or_reject_and_no_severity(seeded_db_path):
    asked(seeded_db_path)

    [card] = [a["card"] for a in cards.handle_list_pending({}, db_path=seeded_db_path)["approvals"] if a["type"] == RISK_CLOSE_PROPOSAL_TYPE]

    assert [a["title"] for a in card["actions"]] == ["Approve", "Reject"]
    assert not any(block.get("type", "").startswith("Input.") for block in card["body"])


# --- blocked again --------------------------------------------------------------------------------------------------------------------------


def entries_for(db: Path, item_id: str, status: str = PENDING):
    return [p for p in of_type(db, RISK_PROPOSAL_TYPE, status) if p.payload["item_id"] == item_id]


def test_logged_closed_and_blocked_again_is_proposed_afresh(seeded_db_path):
    run(seeded_db_path)
    [first] = entries_for(seeded_db_path, "PM-014")
    approve(seeded_db_path, first.id)
    [logged] = [r for r in CsvRiskLog().list_risks() if r.related_item_id == "PM-014"]

    move(seeded_db_path, "PM-014", "in_progress", 19)
    run(seeded_db_path, 19)
    [question] = [p for p in closing(seeded_db_path) if p.payload["risk_id"] == logged.id]
    approve(seeded_db_path, question.id)
    assert entry(logged.id).status == "closed" and entries_for(seeded_db_path, "PM-014") == []

    move(seeded_db_path, "PM-014", "blocked", 20)
    run(seeded_db_path, 22)

    [again] = entries_for(seeded_db_path, "PM-014")
    assert again.id != first.id
    assert f"Blocked again: {logged.id} was about an earlier block and is no longer open." in again.payload["content"]


def test_an_entry_closed_while_its_block_goes_on_still_covers_it(seeded_db_path):
    CsvRiskLog().update_risk("RISK-001", entry("RISK-001").model_copy(update={"status": "closed"}))
    conn = get_connection(seeded_db_path)
    try:
        conn.execute("UPDATE risks SET status = 'closed' WHERE id = 'RISK-001'")
        conn.commit()
    finally:
        conn.close()

    run(seeded_db_path)

    assert entries_for(seeded_db_path, "PM-023") == []


# --- failures -------------------------------------------------------------------------------------------------------------------------------


def test_a_risk_log_that_cannot_be_read_fails_the_run_but_keeps_the_entries_it_proposed(seeded_db_path, tmp_path):
    broken = CsvRiskLog(tmp_path / "missing.csv")

    result = job.run_risk_gap_job(CONFIG, "scripted", moment=at(18), db_path=seeded_db_path, risk_log=broken)

    assert result.status == job.FAILED and "closing could not be checked" in result.detail
    assert entries_for(seeded_db_path, "PM-014")
