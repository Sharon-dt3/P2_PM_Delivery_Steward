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
from pm.channelbrief.tracker_section import TrackerSection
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


def section(content: str = "## Open risks (0)\n- none recorded") -> TrackerSection:
    return TrackerSection("Jira", content, [], (), has_news=False)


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


def test_a_brief_says_a_risk_the_last_one_listed_has_closed(seeded_db_path):
    posted(seeded_db_path, "2026-09-17")
    close(seeded_db_path)

    told = closed_risks.with_closed_risks(section(), seeded_db_path, CHANNEL, "2026-09-18")

    assert "## Closed since the last brief (1)\n- RISK-001: " in told.content
    assert told.has_news
    assert closed_risks.listed_open(told.content) == ()


def test_it_is_said_once_the_next_brief_compares_with_the_one_that_said_it(seeded_db_path):
    posted(seeded_db_path, "2026-09-17")
    close(seeded_db_path)
    told = closed_risks.with_closed_risks(section(), seeded_db_path, CHANNEL, "2026-09-18")
    posted(seeded_db_path, "2026-09-18", told.content)

    later = closed_risks.with_closed_risks(section(), seeded_db_path, CHANNEL, "2026-09-19")

    assert closed_risks.HEADING not in later.content


@pytest.mark.parametrize("how", ["still open", "no brief yet", "another channel", "not posted"])
def test_nothing_is_said_without_a_posted_brief_of_this_channel_listing_a_risk_since_closed(seeded_db_path, how):
    if how != "no brief yet":
        posted(seeded_db_path, "2026-09-17", channel="19:other@thread.tacv2" if how == "another channel" else CHANNEL,
               status="rejected" if how == "not posted" else APPLIED)
    if how != "still open":
        close(seeded_db_path)
    made = section()

    assert closed_risks.with_closed_risks(made, seeded_db_path, CHANNEL, "2026-09-18") is made
