"""The database copy of the risk log can hold a risk about an item of any tracker (RISK-019 about the Jira item CAG-241).

`risks.related_item_id` is a foreign key to the seeded items, so a Jira item failed it: the refresh after an approval was rolled back, the copy stayed stale,
and the gap detector went on believing the item had no risk entry. `risks.item_key` (migration 0008) keeps the tracker's own key with no foreign key.
"""

from __future__ import annotations

import sqlite3

import pytest

from pm.adapters.risk_log import Risk, RiskLogMock, _row_to_risk
from pm.approval.risk_apply import refresh_runtime_copy
from pm.risklog.csv_store import CsvRiskLog, write_risks


def _risk(rid="RISK-019", item="CAG-241", **changes):
    values = {"id": rid, "title": "Test 2 is blocked", "description": "CAG-241 is blocked.", "severity": "medium", "status": "open",
              "related_item_id": item, "opened_at": "2026-10-27"}
    return Risk(**{**values, **changes})


@pytest.fixture()
def csv_log(tmp_path):
    def make(*risks):
        path = tmp_path / "risks.csv"
        write_risks(path, list(risks))
        return CsvRiskLog(path)
    return make


def _columns(db, ids):
    conn = sqlite3.connect(db)
    try:
        return {r[0]: (r[1], r[2]) for r in conn.execute("SELECT id, related_item_id, item_key FROM risks WHERE id IN (%s)" % ",".join("?" * len(ids)), ids)}
    finally:
        conn.close()


def test_the_refresh_after_approving_a_risk_about_a_jira_item_succeeds(seeded_db_path, csv_log):
    log = csv_log(_risk())

    assert refresh_runtime_copy(log, seeded_db_path) == "refreshed"


def test_the_gap_detector_reads_the_jira_item_from_the_copy(seeded_db_path, csv_log):
    refresh_runtime_copy(csv_log(_risk()), seeded_db_path)

    assert [r.related_item_id for r in RiskLogMock(seeded_db_path).list_risks()] == ["CAG-241"]


def test_a_jira_item_is_kept_by_its_key_with_no_foreign_key(seeded_db_path, csv_log):
    refresh_runtime_copy(csv_log(_risk()), seeded_db_path)

    assert _columns(seeded_db_path, ["RISK-019"]) == {"RISK-019": (None, "CAG-241")}


def test_a_seeded_item_is_still_linked_and_keyed(seeded_db_path, csv_log):
    refresh_runtime_copy(csv_log(_risk("RISK-004", "PM-014")), seeded_db_path)

    assert _columns(seeded_db_path, ["RISK-004"]) == {"RISK-004": ("PM-014", "PM-014")}
    assert RiskLogMock(seeded_db_path).get_risk("RISK-004").related_item_id == "PM-014"


def test_a_risk_about_no_item_has_no_item(seeded_db_path, csv_log):
    refresh_runtime_copy(csv_log(_risk("RISK-005", None)), seeded_db_path)

    assert _columns(seeded_db_path, ["RISK-005"]) == {"RISK-005": (None, None)}
    assert RiskLogMock(seeded_db_path).get_risk("RISK-005").related_item_id is None


def test_mixed_risks_all_reach_the_copy_in_one_refresh(seeded_db_path, csv_log):
    log = csv_log(_risk("RISK-004", "PM-014"), _risk("RISK-005", "RSA-91"), _risk("RISK-006", None))

    assert refresh_runtime_copy(log, seeded_db_path) == "refreshed"
    assert {r.id: r.related_item_id for r in RiskLogMock(seeded_db_path).list_risks()} == {"RISK-004": "PM-014", "RISK-005": "RSA-91", "RISK-006": None}


def test_refreshing_twice_changes_nothing(seeded_db_path, csv_log):
    log = csv_log(_risk())

    assert refresh_runtime_copy(log, seeded_db_path) == "refreshed" and refresh_runtime_copy(log, seeded_db_path) == "refreshed"
    assert len(RiskLogMock(seeded_db_path).list_risks()) == 1


def test_a_risk_about_a_jira_item_can_be_created_and_updated_in_the_copy(seeded_db_path):
    mock = RiskLogMock(seeded_db_path)
    mock.create_risk(_risk())

    assert mock.get_risk("RISK-019").related_item_id == "CAG-241"
    mock.update_risk("RISK-019", _risk(item="RSA-91", status="mitigated"))

    changed = mock.get_risk("RISK-019")
    assert (changed.related_item_id, changed.status) == ("RSA-91", "mitigated")


def test_the_item_key_column_exists_after_migration(seeded_db_path):
    conn = sqlite3.connect(seeded_db_path)
    try:
        assert "item_key" in [r[1] for r in conn.execute("PRAGMA table_info(risks)")]
        assert "0008_risk_item_key.sql" in [r[0] for r in conn.execute("SELECT filename FROM schema_migrations")]
    finally:
        conn.close()


def test_a_row_from_a_database_before_the_item_key_column_still_reads():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT 'RISK-001' AS id, 't' AS title, 'd' AS description, 'low' AS severity, 'open' AS status, "
                       "'PM-023' AS related_item_id, '2026-09-10' AS opened_at").fetchone()

    assert _row_to_risk(row).related_item_id == "PM-023"
