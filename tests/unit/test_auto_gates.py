"""The approvals the operator removed on 20 Dec 2026: a weekly report saved, a risk entry recorded and a tracker comment written by the system.

Each gate is off unless its own setting is on, and each goes through the same checks and the same guarded write as a person's approval, recorded
under the system's own approver id. Nothing here sends anything. The rules are in pm.approval.gates; what the system does is pm.approval.service.auto_apply.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from spine.approval.proposals import APPLIED, PENDING, ProposalStore

from pm.adapters.risk_log import RiskLogMock
from pm.adapters.tracker import TrackerMock
from pm.approval import gates, report_apply, service
from pm.approval.audit import AUTO_APPROVER, audit_trail, comments_written_by_the_system_since
from pm.channel.batches import TrackerView, consume
from pm.jobs import weekly_report_job as job
from pm.risk.gaps import find_gaps
from pm.risk.proposals import detect_and_propose
from pm.risk.scripted import ScriptedRiskGateway
from pm.risklog.csv_store import CsvRiskLog, live_risk_log_path
from pm.seed.build import ANCHOR_DATE
from pm.state.snapshot import build_current_snapshot

AS_OF = f"{ANCHOR_DATE.isoformat()}T12:00:00+00:00"
CHANNEL = "19:proj-gamma@thread.tacv2"
TEST_CHANNEL = "19:test-channel@thread.tacv2"
FRIDAY = datetime(2026, 9, 18, 12, 30, tzinfo=timezone.utc)
TZ = "Asia/Colombo"


def record(*, updates=(), blockers=()) -> dict:
    lines = lambda pairs: [{"message_id": m, "text": t, "quote": None} for m, t in pairs]
    return {
        "schema_version": "1.0", "channel_id": CHANNEL, "channel_display_name": "Project Gamma", "date": "2026-09-18", "allowlisted": True,
        "roster": [], "generated_at": "2026-09-18T11:30:00+00:00", "participation": [], "decisions": [], "questions": [],
        "updates": lines(updates), "blockers": lines(blockers),
    }


COMMENTS = record(updates=[("m1", "PM-016 export bug is fixed and in review.")])
WITH_AN_ITEM = record(updates=[("m1", "PM-016 export bug is fixed and in review.")], blockers=[("m6", "The adapter payload shape is undocumented.")])


def tracker_batch(db, tmp_path, data=COMMENTS) -> str:
    path = tmp_path / f"record_{abs(hash(json.dumps(data)))}.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    view = TrackerView.from_adapters(TrackerMock(db_path=db), RiskLogMock(db_path=db))
    return consume(path, view, db_path=db).tracker.proposal_id


def risk_gaps(db) -> dict[str, str]:
    snapshot = build_current_snapshot(db, taken_at=AS_OF, tz_name=TZ)
    return {r.item_id: r.proposal_id for r in detect_and_propose(snapshot, ScriptedRiskGateway(find_gaps(snapshot)), db_path=db)}


def status(db, pid) -> str:
    return ProposalStore(db).get(pid).status


def risk_rows() -> list:
    return CsvRiskLog(live_risk_log_path()).list_risks()


# --- the settings -----------------------------------------------------------------------------------------------------------------------------


def test_every_gate_is_off_unless_its_setting_is_on():
    assert gates.load_gate_policy({}) == gates.GatePolicy()


@pytest.mark.parametrize("text", ["", " ", "many", "-3", "0", "1.5"])
def test_a_daily_cap_that_cannot_be_read_or_is_zero_switches_the_gate_off(text):
    assert gates.load_gate_policy({gates.COMMENTS_VARIABLE: text}).tracker_comments_a_day == 0


def test_the_settings_are_read():
    policy = gates.load_gate_policy(
        {gates.REPORTS_VARIABLE: " a , b ,", gates.RISKS_VARIABLE: "1", gates.COMMENTS_VARIABLE: "5"}
    )

    assert policy == gates.GatePolicy(frozenset({"a", "b"}), True, 5)


def test_risks_are_recorded_only_when_the_setting_is_exactly_one():
    assert not gates.load_gate_policy({gates.RISKS_VARIABLE: "true"}).record_risks


# --- the weekly report ------------------------------------------------------------------------------------------------------------------------


def test_a_report_is_held_while_the_gate_is_off_and_when_it_is_tied_to_no_channel():
    on = gates.GatePolicy(save_reports_for=frozenset({TEST_CHANNEL}))

    assert "off" in gates.report_hold(gates.GatePolicy(), [TEST_CHANNEL])
    assert "not tied to a channel" in gates.report_hold(on, [])
    assert "not tied to a channel" in gates.report_hold(on, ["", ""])


def test_a_report_is_held_when_any_channel_is_not_a_test_channel():
    on = gates.GatePolicy(save_reports_for=frozenset({TEST_CHANNEL}))

    assert gates.report_hold(on, [TEST_CHANNEL]) is None
    assert "1 channel(s)" in gates.report_hold(on, [TEST_CHANNEL, CHANNEL])


def made_report(db):
    return job.run_weekly_report_job(FRIDAY, db_path=db, timezone_name=TZ)


def test_the_system_saves_a_report_for_test_channels_and_never_sends_it(seeded_db_path):
    made = made_report(seeded_db_path)
    on = gates.GatePolicy(save_reports_for=frozenset({TEST_CHANNEL}))

    done = service.auto_apply(made.proposal_id, channel_ids=(TEST_CHANNEL,), gates=on, db_path=seeded_db_path)

    assert done.outcome == service.APPLIED_OUTCOME
    assert status(seeded_db_path, made.proposal_id) == APPLIED
    assert ProposalStore(seeded_db_path).get(made.proposal_id).approver_id == AUTO_APPROVER
    assert (report_apply.reports_dir() / "weekly_report_2026-09-18.md").is_file()
    events = [e["action"] for e in audit_trail(made.proposal_id, db_path=seeded_db_path).events]
    assert "proposal.auto_gate" in events
    assert "proposal.sent" not in events


def test_a_report_for_a_real_channel_stays_pending(seeded_db_path):
    made = made_report(seeded_db_path)
    on = gates.GatePolicy(save_reports_for=frozenset({TEST_CHANNEL}))

    done = service.auto_apply(made.proposal_id, channel_ids=(TEST_CHANNEL, CHANNEL), gates=on, db_path=seeded_db_path)

    assert done.outcome == service.HELD
    assert status(seeded_db_path, made.proposal_id) == PENDING
    assert not (report_apply.reports_dir() / "weekly_report_2026-09-18.md").exists()


def test_the_weekly_job_saves_the_report_itself_when_the_gate_is_on(seeded_db_path, monkeypatch):
    monkeypatch.setenv(gates.REPORTS_VARIABLE, TEST_CHANNEL)
    config = _config(TEST_CHANNEL)

    made = job.run_weekly_report_job(FRIDAY, db_path=seeded_db_path, timezone_name=TZ, channels=((config, "Test"),), publisher=_NowhereToPost())

    assert status(seeded_db_path, made.proposal_id) == APPLIED


def test_the_weekly_job_leaves_the_report_when_a_channel_is_not_a_test_channel(seeded_db_path, monkeypatch):
    monkeypatch.setenv(gates.REPORTS_VARIABLE, TEST_CHANNEL)

    made = job.run_weekly_report_job(FRIDAY, db_path=seeded_db_path, timezone_name=TZ, channels=((_config(CHANNEL), "Real"),), publisher=_NowhereToPost())

    assert status(seeded_db_path, made.proposal_id) == PENDING


def _config(channel_id: str):
    from datetime import time

    from pm.scheduling.config import ProjectScheduleConfig

    return ProjectScheduleConfig(
        channel_id=channel_id, timezone=TZ, working_days=["Mon", "Tue", "Wed", "Thu", "Fri"], morning_brief_time=time(8, 0),
        end_of_day_time=time(17, 0), publish_channel_id=channel_id,
    )


class _NowhereToPost:
    def post_channel_message(self, *_args, **_kwargs):  # pragma: no cover - nothing may be posted by a gate
        raise AssertionError("a gate must not post")


# --- the risk log -----------------------------------------------------------------------------------------------------------------------------


def test_a_risk_entry_is_held_while_the_gate_is_off(seeded_db_path):
    pid = risk_gaps(seeded_db_path)["PM-014"]

    done = service.auto_apply(pid, gates=gates.GatePolicy(), db_path=seeded_db_path)

    assert done.outcome == service.HELD
    assert status(seeded_db_path, pid) == PENDING


def test_the_system_records_a_risk_entry_with_the_default_severity_marked_as_defaulted(seeded_db_path):
    pid = risk_gaps(seeded_db_path)["PM-014"]
    before = {r.id for r in risk_rows()}

    done = service.auto_apply(pid, gates=gates.GatePolicy(record_risks=True), db_path=seeded_db_path)

    (entry,) = [r for r in risk_rows() if r.id not in before]
    assert done.outcome == service.APPLIED_OUTCOME
    assert entry.severity == "medium"
    trail = audit_trail(pid, db_path=seeded_db_path)
    approved = next(e for e in trail.events if e["action"] == "proposal.approved")
    assert approved["actor"] == AUTO_APPROVER
    assert approved["details"]["severity_source"] == "default"
    assert ProposalStore(seeded_db_path).get(pid).approver_id == AUTO_APPROVER


def test_a_person_can_still_change_nothing_about_a_decided_entry_and_a_second_attempt_is_refused(seeded_db_path):
    pid = risk_gaps(seeded_db_path)["PM-014"]
    on = gates.GatePolicy(record_risks=True)
    service.auto_apply(pid, gates=on, db_path=seeded_db_path)

    again = service.auto_apply(pid, gates=on, db_path=seeded_db_path)

    assert again.outcome == service.REFUSED
    assert len([r for r in risk_rows() if r.related_item_id == "PM-014"]) == 1


def test_a_risk_gate_does_nothing_for_a_message_a_closing_or_an_unknown_proposal(seeded_db_path):
    pid = ProposalStore(seeded_db_path).create(
        type="morning_brief", payload={"target_channel": CHANNEL, "local_date": "2026-09-18", "content": "x"},
        original_model_output={}, source_refs=[], idempotency_key="k",
    ).id

    done = service.auto_apply(pid, gates=gates.GatePolicy(record_risks=True, tracker_comments_a_day=9), db_path=seeded_db_path)

    assert done.outcome == service.HELD
    assert "not one a gate was removed for" in done.detail
    assert service.auto_apply("nope", gates=gates.GatePolicy(), db_path=seeded_db_path).outcome == service.REFUSED


def test_a_gap_proposed_with_the_gate_on_is_recorded_the_moment_it_is_made(seeded_db_path, monkeypatch):
    monkeypatch.setenv(gates.RISKS_VARIABLE, "1")
    before = {r.id for r in risk_rows()}

    made = risk_gaps(seeded_db_path)

    assert {status(seeded_db_path, pid) for pid in made.values()} == {APPLIED}
    assert {r.id for r in risk_rows()} - before


def test_a_gap_proposed_with_the_gate_off_waits_as_before(seeded_db_path):
    made = risk_gaps(seeded_db_path)

    assert {status(seeded_db_path, pid) for pid in made.values()} == {PENDING}


# --- the tracker ------------------------------------------------------------------------------------------------------------------------------


def test_a_tracker_batch_is_held_while_the_gate_is_off(seeded_db_path, tmp_path):
    pid = tracker_batch(seeded_db_path, tmp_path)

    assert service.auto_apply(pid, gates=gates.GatePolicy(), db_path=seeded_db_path).outcome == service.HELD
    assert status(seeded_db_path, pid) == PENDING


def test_the_system_writes_a_batch_of_only_comments_within_the_cap(seeded_db_path, tmp_path):
    pid = tracker_batch(seeded_db_path, tmp_path)
    tracker = TrackerMock(db_path=seeded_db_path)

    done = service.auto_apply(pid, gates=gates.GatePolicy(tracker_comments_a_day=5), db_path=seeded_db_path, tracker=tracker)

    assert done.outcome == service.APPLIED_OUTCOME
    assert status(seeded_db_path, pid) == APPLIED
    assert any("fixed and in review" in c.body for c in tracker.list_comments("PM-016"))


def test_a_batch_that_would_create_an_item_is_left_for_a_person_whole(seeded_db_path, tmp_path):
    pid = tracker_batch(seeded_db_path, tmp_path, WITH_AN_ITEM)

    done = service.auto_apply(pid, gates=gates.GatePolicy(tracker_comments_a_day=5), db_path=seeded_db_path)

    assert done.outcome == service.HELD
    assert "only comments" in done.detail
    assert status(seeded_db_path, pid) == PENDING


def test_a_batch_that_would_pass_the_daily_cap_is_left_for_a_person(seeded_db_path, tmp_path):
    pid = tracker_batch(seeded_db_path, tmp_path)
    on = gates.GatePolicy(tracker_comments_a_day=1)
    tracker = TrackerMock(db_path=seeded_db_path)
    ProposalStore(seeded_db_path)  # the first batch uses the one comment the cap allows
    assert service.auto_apply(pid, gates=on, db_path=seeded_db_path, tracker=tracker).outcome == service.APPLIED_OUTCOME
    other = tracker_batch(seeded_db_path, tmp_path, record(updates=[("m2", "PM-017 is waiting on the review.")]))

    done = service.auto_apply(other, gates=on, db_path=seeded_db_path, tracker=tracker)

    assert done.outcome == service.HELD
    assert "past the cap of 1" in done.detail
    assert status(seeded_db_path, other) == PENDING


def test_the_cap_counts_only_what_the_system_wrote_today(seeded_db_path, tmp_path):
    pid = tracker_batch(seeded_db_path, tmp_path)
    service.auto_apply(pid, gates=gates.GatePolicy(tracker_comments_a_day=5), db_path=seeded_db_path, tracker=TrackerMock(db_path=seeded_db_path))
    now = datetime.now(timezone.utc)

    assert comments_written_by_the_system_since(now - timedelta(hours=1), db_path=seeded_db_path) == 1
    assert comments_written_by_the_system_since(now + timedelta(hours=1), db_path=seeded_db_path) == 0


def test_a_comment_a_person_approved_is_not_counted_against_the_system(seeded_db_path, tmp_path):
    pid = tracker_batch(seeded_db_path, tmp_path)
    policy = service.ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}))
    service.approve_and_send(pid, approver_id="sharon.silva", policy=policy, db_path=seeded_db_path, tracker=TrackerMock(db_path=seeded_db_path))

    assert comments_written_by_the_system_since(datetime.now(timezone.utc) - timedelta(hours=1), db_path=seeded_db_path) == 0


def test_a_batch_consumed_with_the_gate_on_is_written_the_moment_it_is_made(seeded_db_path, tmp_path, monkeypatch):
    monkeypatch.setenv(gates.COMMENTS_VARIABLE, "5")
    monkeypatch.setenv("PM_TRACKER", "mock")

    pid = tracker_batch(seeded_db_path, tmp_path)

    assert status(seeded_db_path, pid) == APPLIED


# --- the first send, and what is still never automatic ----------------------------------------------------------------------------------------


def test_the_first_approval_rule_is_one_switch_and_off_means_zero(monkeypatch):
    monkeypatch.setenv("PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN", "0")
    assert not service.load_approval_policy().auto_approve_requires_first_human
    monkeypatch.setenv("PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN", "")
    assert service.load_approval_policy().auto_approve_requires_first_human


def test_brief_auto_approve_still_never_takes_a_risk_entry_or_a_tracker_batch(seeded_db_path, tmp_path):
    risk = risk_gaps(seeded_db_path)["PM-014"]
    batch = tracker_batch(seeded_db_path, tmp_path)
    policy = service.ApprovalPolicy(auto_approve=True, auto_approve_requires_first_human=False)

    for pid in (risk, batch):
        assert service.auto_approve_and_send(pid, policy=policy, db_path=seeded_db_path).outcome == service.HELD
        assert status(seeded_db_path, pid) == PENDING


def test_auto_apply_made_never_raises_and_ignores_other_proposals(seeded_db_path):
    pid = ProposalStore(seeded_db_path).create(
        type="morning_brief", payload={"target_channel": CHANNEL, "local_date": "2026-09-18", "content": "x"},
        original_model_output={}, source_refs=[], idempotency_key="k2",
    )

    assert service.auto_apply_made(pid, seeded_db_path) is None
    assert service.auto_apply_made(pid, "/no/such/folder/db.sqlite") is None
