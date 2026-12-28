"""P2's jobs end to end with PM_TRACKER=azure_devops, against a simulated Azure DevOps. Nothing here reaches a real one, a real model or the live files:
P2's own test setup (conftest) points the risk log, the reports and the mirror at stand-ins, and every job runs on a temporary database."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from datetime import datetime, time, timezone

import pytest
from azure_devops_fake import SPRINT_ONE, FakeAzureDevOps, tracker, update, work
from spine.approval.proposals import PENDING, ProposalStore

from pm.adapters import tracker_factory
from pm.adapters.risk_log import RiskLogMock
from pm.approval import service
from pm.approval.service import ApprovalPolicy
from pm.channel.batches import TrackerView, consume
from pm.eval.pm12_cases import ScriptedGateway
from pm.jobs import risk_gap_job, tracker_delta_job
from pm.jobs.end_of_day_job import run_end_of_day_job
from pm.jobs.morning_brief_job import run_morning_brief_job
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.scheduling.config import ProjectScheduleConfig
from pm.state.snapshot import UNMAPPED, build_current_snapshot

CHANNEL = "19:azure-devops-channel@thread.tacv2"
MORNING = datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc)  # Wed 08:00 in Colombo
EVENING = datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc)  # Wed 17:00 in Colombo
CLOSING = "2026-09-16T04:30:00Z"  # Wed 10:00 in Colombo, between the two
MANUAL = ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}))
SPRINTS = {
    "name": "Field Service Portal",
    "children": [{"name": "Sprint 1", "attributes": {"startDate": "2026-09-07T00:00:00Z", "finishDate": "2026-09-18T00:00:00Z"}}],
}


def config() -> ProjectScheduleConfig:
    return ProjectScheduleConfig(
        channel_id=CHANNEL,
        timezone="Asia/Colombo",
        working_days=["Mon", "Tue", "Wed", "Thu", "Fri"],
        morning_brief_time=time(8, 0),
        end_of_day_time=time(17, 0),
    )


def a_project_on_wednesday() -> FakeAzureDevOps:
    """Five items. FSP-2 is closed on the Wednesday, between the morning brief and the evening; FSP-4 has been blocked since the 10th."""
    return FakeAzureDevOps(
        [
            work(1, "Active", "Build the list", assignee=("ann@dt3.example", "Ann"), iteration=SPRINT_ONE, created="2026-09-01T04:30:00Z"),
            work(
                2,
                "Closed",
                "Fix the login",
                assignee=("bo@dt3.example", "Bo"),
                iteration=SPRINT_ONE,
                created="2026-09-01T04:30:00Z",
                **{"Microsoft.VSTS.Common.StateChangeDate": CLOSING, "Microsoft.VSTS.Common.ClosedDate": CLOSING},
            ),
            work(3, "Removed", "Dropped idea", created="2026-09-02T04:30:00Z"),
            work(
                4,
                "Blocked",
                "Wait for the vendor",
                assignee=("ann@dt3.example", "Ann"),
                iteration=SPRINT_ONE,
                created="2026-09-02T04:30:00Z",
                **{"Microsoft.VSTS.Common.StateChangeDate": "2026-09-10T04:30:00Z"},
            ),
            work(5, "New", "Not yet planned", created="2026-09-03T04:30:00Z"),
        ],
        updates={
            2: [
                update(1, "2026-09-01T04:30:00Z", (None, "New")),
                update(2, "2026-09-14T04:30:00Z", ("New", "Active")),
                update(3, CLOSING, ("Active", "Closed")),
            ],
            4: [update(1, "2026-09-02T04:30:00Z", (None, "New")), update(2, "2026-09-10T04:30:00Z", ("New", "Blocked"))],
        },
        sprints=SPRINTS,
    )


@pytest.fixture()
def azure_devops(monkeypatch):
    fake = a_project_on_wednesday()
    monkeypatch.setenv("PM_TRACKER", "azure_devops")
    monkeypatch.setitem(tracker_factory._built, "azure_devops", tracker(fake))
    return fake


def test_the_snapshot_holds_the_azure_devops_items_as_p2_sees_them(azure_devops, seeded_db_path):
    snapshot = build_current_snapshot(db_path=seeded_db_path, taken_at=EVENING.isoformat(), tz_name="Asia/Colombo")

    found = {i.id: (i.status, i.raw_status, i.sprint_id, i.assignee_id) for i in snapshot.items}
    assert found == {
        "FSP-1": ("in_progress", "in_progress", SPRINT_ONE, "ann@dt3.example"),
        "FSP-2": ("done", "done", SPRINT_ONE, "bo@dt3.example"),
        "FSP-3": (UNMAPPED, "Removed", "none", None),  # a state the mapping does not list: never filed under the nearest status
        "FSP-4": ("blocked", "blocked", SPRINT_ONE, "ann@dt3.example"),
        "FSP-5": ("backlog", "backlog", "none", None),
    }


def test_the_morning_brief_is_made_from_the_azure_devops_items_as_they_stood_that_morning(azure_devops, seeded_db_path):
    result = run_morning_brief_job(config(), ScriptedGateway(), moment=MORNING, db_path=seeded_db_path, policy=MANUAL)

    assert result.status == "generated" and result.delivery_status == "proposed"
    content = result.brief.content
    assert "Ann: FSP-4 (Wait for the vendor)." in content.split("## Blockers")[0]  # blocked since the 10th
    assert "Bo: FSP-2 (Fix the login)." in content  # closed at 10:00, so still pending at 08:00: the history was used
    assert "FSP-3 (Dropped idea): nobody is assigned; status UNMAPPED (the tracker says 'Removed')." in content
    assert result.brief.facts.sprint.display_name == "Sprint 1" and result.brief.facts.sprint.total_items == 3


def test_the_end_of_day_summary_says_what_moved_in_azure_devops_words_and_p2s(azure_devops, seeded_db_path):
    result = run_end_of_day_job(config(), ScriptedSummaryGateway(), moment=EVENING, db_path=seeded_db_path, policy=MANUAL)

    assert result.status == "summarised" and result.morning_source == "reconstructed"
    assert 'FSP-2 moved from Active to Closed (in_progress to done). Title: "Fix the login". Owner: Bo.' in result.summary.content
    assert "1 other item has a status the tracker does not map (UNMAPPED)" in result.summary.content


def test_the_tracker_delta_proposes_the_one_item_that_moved(azure_devops, seeded_db_path):
    result = tracker_delta_job.run_tracker_delta_job(config(), "azure-channel", ScriptedSummaryGateway(), moment=EVENING, db_path=seeded_db_path, policy=MANUAL)

    assert result.status == tracker_delta_job.SUMMARISED and result.changed_items == ["FSP-2"] and result.delivery_status == "proposed"


def test_every_job_only_reads_azure_devops(azure_devops, seeded_db_path):
    run_morning_brief_job(config(), ScriptedGateway(), moment=MORNING, db_path=seeded_db_path, policy=MANUAL)
    run_end_of_day_job(config(), ScriptedSummaryGateway(), moment=EVENING, db_path=seeded_db_path, policy=MANUAL)
    tracker_delta_job.run_tracker_delta_job(config(), "azure-channel", ScriptedSummaryGateway(), moment=EVENING, db_path=seeded_db_path, policy=MANUAL)

    assert azure_devops.requests
    assert azure_devops.writes == []
    assert {r.method for r in azure_devops.requests} <= {"GET", "POST"}
    assert {r.url.path.rsplit("/", 1)[-1] for r in azure_devops.requests if r.method == "POST"} == {"wiql", "workitemsbatch"}


def test_no_batch_is_proposed_for_azure_devops_and_one_left_from_before_is_refused_on_approval(azure_devops, seeded_db_path, tmp_path):
    record = {
        "schema_version": "1.0", "channel_id": CHANNEL, "channel_display_name": "Azure channel", "date": "2026-09-16", "allowlisted": True, "roster": [],
        "generated_at": "2026-09-16T11:30:00+00:00", "participation": [], "decisions": [], "questions": [], "blockers": [],
        "updates": [{"message_id": "m1", "text": "FSP-1 is done and in review.", "quote": None}],
    }
    path = tmp_path / "record.json"
    path.write_text(json.dumps(record), encoding="utf-8")
    view = TrackerView.from_adapters(tracker_factory.get_tracker(db_path=seeded_db_path), RiskLogMock(db_path=seeded_db_path))
    assert consume(path, view, db_path=seeded_db_path).tracker.proposal_id is None  # it is only read: nothing is proposed
    proposal_id = consume(path, replace(view, writable=True), db_path=seeded_db_path).tracker.proposal_id  # one made before that rule
    asked_before = len(azure_devops.requests)

    result = service.approve_and_send(proposal_id, approver_id="sharon.silva", policy=MANUAL, db_path=seeded_db_path)

    assert result.outcome == service.SEND_FAILED and "read-only" in result.detail and "Azure DevOps" in result.detail
    assert azure_devops.writes == []
    assert not [r for r in azure_devops.requests[asked_before:] if r.method != "GET" and not r.url.path.endswith(("wiql", "workitemsbatch"))]


# ---- gap detection: a blocker with no risk-log entry


def _risk_ids(db):
    conn = sqlite3.connect(db)
    try:
        return [row[0] for row in conn.execute("SELECT id FROM risks ORDER BY id")]
    finally:
        conn.close()


def _proposed_items(db):
    return sorted(p.payload["item_id"] for p in ProposalStore(db).list_by_status(PENDING))


def test_gap_detection_proposes_the_one_azure_devops_blocker_that_has_no_risk_log_entry(azure_devops, seeded_db_path):
    before = _risk_ids(seeded_db_path)

    result = risk_gap_job.run_risk_gap_job(config(), "scripted", moment=EVENING, db_path=seeded_db_path)

    assert result.status == risk_gap_job.PROPOSED, result.detail  # a failed read would say FAILED here, the job never raises
    assert result.items == ["FSP-4"] and _proposed_items(seeded_db_path) == ["FSP-4"]
    assert _risk_ids(seeded_db_path) == before  # a proposal is not an entry: nothing is written to the risk log


def test_gap_detection_run_again_the_same_day_proposes_nothing_new(azure_devops, seeded_db_path):
    risk_gap_job.run_risk_gap_job(config(), "scripted", moment=EVENING, db_path=seeded_db_path)

    again = risk_gap_job.run_risk_gap_job(config(), "scripted", moment=EVENING, db_path=seeded_db_path)

    assert again.status == risk_gap_job.NOTHING_NEW and again.proposals == [] and _proposed_items(seeded_db_path) == ["FSP-4"]


def test_a_blocker_a_risk_log_entry_already_names_is_not_proposed(azure_devops, seeded_db_path):
    conn = sqlite3.connect(seeded_db_path)
    conn.execute(
        "INSERT INTO risks (id, title, description, severity, status, related_item_id, opened_at, source) VALUES "
        "('RISK-050', 'Vendor delay', 'Waiting on the vendor.', 'low', 'open', 'FSP-4', '2026-09-11', 'seed')"
    )
    conn.commit()
    conn.close()

    result = risk_gap_job.run_risk_gap_job(config(), "scripted", moment=EVENING, db_path=seeded_db_path)

    assert result.status == risk_gap_job.NOTHING_NEW and _proposed_items(seeded_db_path) == []


def test_a_blocker_not_yet_old_enough_is_left_alone_and_no_model_is_set_up(azure_devops, seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "30")  # FSP-4 has been blocked 6 days at this moment
    monkeypatch.setattr(risk_gap_job, "_gateway", lambda kind, gaps: pytest.fail("a model was set up for a day with nothing to propose"))

    result = risk_gap_job.run_risk_gap_job(config(), "llm", moment=EVENING, db_path=seeded_db_path)

    assert result.status == risk_gap_job.NOTHING_NEW and _proposed_items(seeded_db_path) == []


def test_gap_detection_only_reads_azure_devops(azure_devops, seeded_db_path):
    risk_gap_job.run_risk_gap_job(config(), "scripted", moment=EVENING, db_path=seeded_db_path)

    assert azure_devops.requests and azure_devops.writes == []
