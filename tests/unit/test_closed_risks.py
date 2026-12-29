"""A person closing a risk themselves, and the next morning brief saying so once.

The seeded sample project on a temporary database, with a per-test copy of the risk log (conftest). RISK-001 is open.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from spine.approval.proposals import APPLIED

from pm.approval import service
from pm.approval.proposals import BRIEF_PROPOSAL_TYPE
from pm.channelbrief import closed_risks
from pm.risk.closing import RISK_CLOSE_PROPOSAL_TYPE
from pm.risklog.csv_store import CsvRiskLog
from pm.storage.db import get_connection

POLICY = service.ApprovalPolicy(approver_ids=frozenset({"lead"}), auto_approve=True, auto_approve_requires_first_human=False)
CHANNEL = "19:real@thread.tacv2"
LISTED = "## Blocked (0)\n- none recorded\n\n## Open risks (1)\n- RISK-001: Something is stuck (high, PM-023)\n\n## Other (1)\n- RISK-002: not a risk line here"


def posted(db: Path, day: str, content: str = LISTED, *, channel: str = CHANNEL, status: str = APPLIED) -> None:
    conn = get_connection(db)
    try:
        conn.execute(
            "INSERT INTO proposals (id, type, status, payload, original_model_output, source_refs, created_at, idempotency_key)"
            " VALUES (?, ?, ?, json_object('channel_id', ?, 'local_date', ?, 'content', ?), '{}', '[]', ?, ?)",
            (f"brief-{channel}-{day}", BRIEF_PROPOSAL_TYPE, status, channel, day, content, f"{day}T02:30:00+00:00", f"{channel}:{day}"),
        )
        conn.commit()
    finally:
        conn.close()


def close(db: Path, risk_id: str = "RISK-001", who: str = "lead"):
    return service.close_risk(risk_id, approver_id=who, reason="access was given", db_path=db, policy=POLICY)


def test_an_approver_closes_an_open_entry_and_the_log_and_the_audit_say_so(seeded_db_path):
    result = close(seeded_db_path)

    assert result.outcome == service.APPLIED_OUTCOME, result.detail
    assert CsvRiskLog().get_risk("RISK-001").status == "closed"
    assert [e["action"] for e in _audit(seeded_db_path)] == ["risk.closed"]


def _audit(db: Path) -> list[dict]:
    conn = get_connection(db)
    try:
        return [dict(row) for row in conn.execute("SELECT actor, action, entity_type FROM audit WHERE entity_id = 'RISK-001'")]
    finally:
        conn.close()


@pytest.mark.parametrize(("risk_id", "who"), [("RISK-001", "someone else"), ("RISK-999", "lead")])
def test_nothing_is_closed_by_someone_not_an_approver_or_for_an_entry_that_is_not_there(seeded_db_path, risk_id, who):
    before = [r.status for r in CsvRiskLog().list_risks()]

    assert close(seeded_db_path, risk_id, who).outcome == service.REFUSED
    assert [r.status for r in CsvRiskLog().list_risks()] == before


def test_an_entry_is_closed_only_once(seeded_db_path):
    close(seeded_db_path)

    again = close(seeded_db_path)

    assert again.outcome == service.REFUSED
    assert "already closed" in again.detail


LATER = "2099-01-02"  # a brief posted after anything a test closes
NO_SPRINT = "**From Jira**\n\nNot available: no sprint is running."


def told(db, day: str = "2026-09-18") -> str:
    return closed_risks.closed_block(db, CHANNEL, day)


def test_a_closing_is_said_even_when_the_last_brief_listed_no_risks(seeded_db_path):
    posted(seeded_db_path, "2026-09-17", NO_SPRINT)
    close(seeded_db_path)

    assert told(seeded_db_path).startswith("## Closed since the last brief (1)\n- RISK-001: ")


def test_it_is_said_once_the_next_brief_does_not_repeat_it(seeded_db_path):
    posted(seeded_db_path, "2026-09-17")
    close(seeded_db_path)
    posted(seeded_db_path, LATER, f"{NO_SPRINT}\n\n{told(seeded_db_path)}")

    assert told(seeded_db_path, "2099-01-03") == ""


def test_a_hand_edit_of_the_log_is_said_when_the_last_brief_listed_the_entry(seeded_db_path):
    posted(seeded_db_path, "2026-09-17")
    close(seeded_db_path)
    _forget_the_audit(seeded_db_path)

    assert "- RISK-001: " in told(seeded_db_path)


def test_an_approved_closing_proposal_is_said_too(seeded_db_path):
    posted(seeded_db_path, "2026-09-17", NO_SPRINT)
    close(seeded_db_path)
    _forget_the_audit(seeded_db_path)
    conn = get_connection(seeded_db_path)
    try:
        conn.execute(
            "INSERT INTO proposals (id, type, status, payload, original_model_output, source_refs, created_at, idempotency_key)"
            " VALUES ('closing', ?, ?, json_object('risk_id', 'RISK-001'), '{}', '[]', '2026-09-17T03:00:00+00:00', 'closing')",
            (RISK_CLOSE_PROPOSAL_TYPE, APPLIED),
        )
        conn.execute(
            "INSERT INTO audit (actor, action, entity_type, entity_id, details, created_at)"
            " VALUES ('lead', 'proposal.approved', 'proposal', 'closing', '{}', '2026-09-17T04:00:00+00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    assert "- RISK-001: " in told(seeded_db_path)


def _forget_the_audit(db: Path) -> None:
    conn = get_connection(db)
    try:
        conn.execute("DELETE FROM audit WHERE action = 'risk.closed'")
        conn.commit()
    finally:
        conn.close()


@pytest.mark.parametrize("how", ["still open", "no brief yet", "another channel", "not posted", "closed before the last brief"])
def test_nothing_is_said_when_there_is_no_news_of_a_closing(seeded_db_path, how):
    if how not in ("no brief yet", "closed before the last brief"):
        posted(seeded_db_path, "2026-09-17", channel="19:other@thread.tacv2" if how == "another channel" else CHANNEL,
               status="rejected" if how == "not posted" else APPLIED)
    if how != "still open":
        close(seeded_db_path)
    if how == "closed before the last brief":
        posted(seeded_db_path, LATER, NO_SPRINT)

    assert told(seeded_db_path, "2099-01-03" if how == "closed before the last brief" else "2026-09-18") == ""
