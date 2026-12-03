"""With a real tracker, the weekly report lists only risks tied to one of its tickets.

The risk log is shared: it holds the seeded sample project's entries and ones raised from chat that name no item. Neither is a risk to the project the
report is about, and they once filled all five places while the real ones did not appear.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pm.adapters.risk_log import Risk
from pm.reporting.weekly import compute_weekly_facts, render_weekly_report
from pm.reporting.weekly_check import check_report
from pm.state.snapshot import build_current_snapshot

FRIDAY = datetime(2026, 9, 18, 12, 30, tzinfo=timezone.utc)


def snapshots(db, risks_for):
    taken = [build_current_snapshot(db, taken_at=(FRIDAY - n * timedelta(days=7)).isoformat(), tz_name="Asia/Colombo") for n in (0, 1, 2)]
    end = taken[0]
    return [end.model_copy(update={"risks": risks_for(end)}), *taken[1:]]


def risk(number: int, related: str | None, severity: str = "medium", status: str = "open") -> Risk:
    return Risk(id=f"RISK-{number:03d}", title=f"risk number {number}", description="d", severity=severity, status=status, related_item_id=related,
                opened_at="2026-09-01")


def mixed(end) -> list[Risk]:
    ticket = end.items[0].id
    return [risk(1, None, "high"), risk(2, "ZZZ-9", "high"), risk(3, ticket, "low"), risk(4, ticket, "medium"), risk(5, ticket, status="closed")]


def report(db, monkeypatch, kind: str | None, risks_for=mixed):
    taken = snapshots(db, risks_for)  # read from the sample tracker, then judged under the setting
    if kind:
        monkeypatch.setenv("PM_TRACKER", kind)
    facts = compute_weekly_facts(*taken)
    text = render_weekly_report(facts)
    return facts, text, check_report(facts, text, *taken)


def test_with_a_real_tracker_only_risks_tied_to_its_tickets_are_listed_and_the_rest_are_counted(seeded_db_path, monkeypatch):
    facts, text, problems = report(seeded_db_path, monkeypatch, "jira")

    assert [r.risk_id for r in facts.top_risks] == ["RISK-004", "RISK-003"]  # high-severity entries with no ticket no longer take the places
    assert "RISK-001" not in text and "RISK-002" not in text
    assert "- Not listed: 2 open risk-log entries are tied to no ticket." in text
    assert problems == []  # the new figure recomputes like every other


def test_the_same_rule_for_azure_devops(seeded_db_path, monkeypatch):
    facts, _text, problems = report(seeded_db_path, monkeypatch, "azure_devops")

    assert [r.risk_id for r in facts.top_risks] == ["RISK-004", "RISK-003"] and facts.risks_not_tied == 2 and problems == []


def test_when_no_open_risk_names_a_ticket_it_says_that_and_not_that_there_is_none(seeded_db_path, monkeypatch):
    _facts, text, problems = report(seeded_db_path, monkeypatch, "jira", lambda end: [risk(1, None, "high")])

    assert "- No open risk tied to a ticket is recorded." in text and "- Not listed: 1 open risk-log entry is tied to no ticket." in text
    assert problems == []


def test_with_the_sample_tracker_every_open_risk_counts_as_before(seeded_db_path, monkeypatch):
    facts, text, problems = report(seeded_db_path, monkeypatch, None)

    assert [r.risk_id for r in facts.top_risks] == ["RISK-001", "RISK-002", "RISK-004", "RISK-003"]
    assert facts.risks_not_tied == 0 and "Not listed" not in text and problems == []
