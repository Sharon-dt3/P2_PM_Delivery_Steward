"""An edit made in the risk log file by hand reaches what reads the database's copy: the channel brief, the weekly report and gap detection."""

from __future__ import annotations

from datetime import datetime, time, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import ProposalStore

from pm.adapters.risk_log import RiskLogMock
from pm.approval import service
from pm.jobs import channel_brief_job, risk_gap_job
from pm.jobs.weekly_report_job import run_weekly_report_job
from pm.risklog.csv_store import CsvRiskLog, live_risk_log_path
from pm.risklog.runtime import REFRESHED, SKIPPED, follow_the_log
from pm.scheduling.config import ProjectScheduleConfig

MOMENT = datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc)  # 08:00 on a Wednesday in Colombo
CONFIG = ProjectScheduleConfig(
    channel_id="19:real@thread.tacv2", timezone="Asia/Colombo", working_days=["Mon", "Tue", "Wed", "Thu", "Fri"],
    morning_brief_time=time(8, 0), end_of_day_time=time(17, 45),
)


@pytest.fixture()
def db(seeded_db_path, monkeypatch) -> Path:
    """The seeded database, named as the configured one."""
    monkeypatch.setenv("PM_DB_PATH", str(seeded_db_path))
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.delenv("PM_AUTO_APPROVE", raising=False)
    return seeded_db_path


def close_by_hand(risk_id: str = "RISK-001") -> None:
    log = CsvRiskLog()
    log.update_risk(risk_id, log.get_risk(risk_id).model_copy(update={"status": "closed"}))


def copy_status(db: Path, risk_id: str = "RISK-001") -> str:
    return RiskLogMock(db).get_risk(risk_id).status


def brief(db: Path, tmp_path: Path, **options):
    return channel_brief_job.run_channel_brief_job(
        CONFIG, "p1-agent-test", "morning", moment=MOMENT, db_path=db, outcomes_dir=tmp_path / "no_outcomes", policy=service.ApprovalPolicy(),
        tracker=True, **options,
    )


def test_the_configured_database_follows_the_file(db):
    close_by_hand()
    assert copy_status(db) == "open"

    assert follow_the_log(db) == REFRESHED and copy_status(db) == "closed"


def test_another_database_is_left_alone(seeded_db_path, monkeypatch):
    monkeypatch.delenv("PM_DB_PATH", raising=False)
    close_by_hand()

    assert follow_the_log(seeded_db_path) == SKIPPED and copy_status(seeded_db_path) == "open"


def test_a_file_with_a_mistake_changes_nothing(db):
    path = live_risk_log_path()
    path.write_text(path.read_text().replace(",open,PM-023", ",Closed,PM-023"))

    assert follow_the_log(db).startswith("stale: RiskLogDataError") and copy_status(db) == "open"


def test_a_risk_closed_by_hand_leaves_the_next_morning_brief(db, tmp_path):
    before = brief(db, tmp_path, dry_run=True)
    assert "Auth flow token refresh" in before.message
    close_by_hand()

    result = brief(db, tmp_path)

    content = ProposalStore(db).get(result.proposal_id).payload["content"]
    assert "Auth flow token refresh" not in content.split("## Open risks")[1]


def test_a_dry_run_changes_nothing(db, tmp_path):
    close_by_hand()

    brief(db, tmp_path, dry_run=True)

    assert copy_status(db) == "open"


def test_gap_detection_follows_the_file_first(db):
    close_by_hand()

    risk_gap_job.run_risk_gap_job(CONFIG, "scripted", moment=MOMENT, db_path=db)

    assert copy_status(db) == "closed"


def test_the_weekly_report_follows_the_file_first(db):
    close_by_hand()

    run_weekly_report_job(MOMENT, db_path=db, propose=False)

    assert copy_status(db) == "closed"
