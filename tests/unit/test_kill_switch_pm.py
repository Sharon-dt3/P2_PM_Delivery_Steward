"""DEB's kill switch (PL-04, ADR-020) in the PM Delivery Steward: while the flag file is there nothing is posted, nobody
approves a post, no card is handed out, and nothing is marked failed -- an approved message stays approved and goes once the switch is
released. Writes that post nothing (the risk log, the tracker, a saved report) go on. Stand-in files in a temporary folder; the real
flag is never read.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from p1.adapters.teams_publisher_mock import LogPublisher
from spine.approval.kill_switch import HELD_BY_KILL_SWITCH, KILL_SWITCH_VARIABLE
from spine.approval.proposals import APPLIED, APPROVED, PENDING, REJECTED, ProposalStore

from pm.approval import cards, service
from pm.approval.card_delivery import claim_new_approvals
from pm.approval.proposals import NUDGE_PROPOSAL_TYPE

APPROVER = "sharon"
POLICY = service.ApprovalPolicy(approver_ids=frozenset({APPROVER}))
AUTO = service.ApprovalPolicy(approver_ids=frozenset({APPROVER}), auto_approve=True, auto_approve_requires_first_human=False)
NOW = datetime(2026, 10, 8, 6, 0, tzinfo=timezone.utc)


@pytest.fixture()
def flag(tmp_path: Path, monkeypatch) -> Path:
    path = tmp_path / "kill_switch.json"
    monkeypatch.setenv(KILL_SWITCH_VARIABLE, str(path))
    return path


def press(flag: Path) -> None:
    flag.write_text(json.dumps({"by": "someone"}), encoding="utf-8")


@pytest.fixture()
def log(tmp_path) -> LogPublisher:
    return LogPublisher(tmp_path / "out.jsonl")


def brief(db, n: int = 1) -> str:
    return ProposalStore(db).create(
        type="morning_brief_publish",
        payload={"target_channel": f"19:c{n}@thread.tacv2", "local_date": "2026-10-08", "content": f"Brief {n}"},
        original_model_output={"content": f"Brief {n}"}, source_refs=[], idempotency_key=f"brief-{n}",
    ).id


def status(db, proposal_id: str) -> str:
    return ProposalStore(db).get(proposal_id).status


def test_the_outcome_a_held_message_reports_is_the_one_every_agent_uses():
    assert service.HELD_BY_KILL_SWITCH == HELD_BY_KILL_SWITCH == "held_by_kill_switch"


# --- a person approving -----------------------------------------------------------------------------------------------------------


def test_approving_a_brief_while_pressed_approves_and_sends_nothing_and_it_goes_once_released(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)
    press(flag)

    held = service.approve_and_send(pid, approver_id=APPROVER, publisher=log, policy=POLICY, db_path=seeded_db_path)

    assert held.outcome == service.HELD_BY_KILL_SWITCH
    assert "kill switch" in held.detail.lower()
    assert status(seeded_db_path, pid) == PENDING and log.read_log() == []
    flag.unlink()

    sent = service.approve_and_send(pid, approver_id=APPROVER, publisher=log, policy=POLICY, db_path=seeded_db_path)

    assert sent.outcome == service.SENT and status(seeded_db_path, pid) == APPLIED and len(log.read_log()) == 1


def test_a_person_who_may_not_approve_is_told_so_not_that_the_switch_is_pressed(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)
    press(flag)

    result = service.approve_and_send(pid, approver_id="stranger", publisher=log, policy=POLICY, db_path=seeded_db_path)

    assert result.outcome == service.REFUSED and "authorised" in result.detail


def test_rejecting_while_pressed_still_works(flag, seeded_db_path):
    pid = brief(seeded_db_path)
    press(flag)

    result = service.reject(pid, approver_id=APPROVER, policy=POLICY, db_path=seeded_db_path)

    assert result.outcome == service.REJECTED_OUTCOME and status(seeded_db_path, pid) == REJECTED


def test_the_button_on_a_card_is_held_like_any_other_approval(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)
    press(flag)

    result = cards.handle_card_action(
        {"action": "approve", "proposal_id": pid}, authenticated_user_id=APPROVER, publisher=log, policy=POLICY, db_path=seeded_db_path,
    )

    assert HELD_BY_KILL_SWITCH in json.dumps(result) and status(seeded_db_path, pid) == PENDING and log.read_log() == []


# --- one already approved ---------------------------------------------------------------------------------------------------------


def test_an_approved_brief_is_not_sent_while_pressed_stays_approved_and_goes_once_when_released(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)
    ProposalStore(seeded_db_path).approve(pid, approver_id=APPROVER)
    press(flag)

    held = service.send_approved(pid, publisher=log, policy=POLICY, db_path=seeded_db_path)

    assert held.outcome == service.HELD_BY_KILL_SWITCH
    assert status(seeded_db_path, pid) == APPROVED and log.read_log() == []  # not failed, not applied
    flag.unlink()

    sent = service.send_approved(pid, publisher=log, policy=POLICY, db_path=seeded_db_path)

    assert sent.outcome == service.SENT and len(log.read_log()) == 1
    assert service.send_approved(pid, publisher=log, policy=POLICY, db_path=seeded_db_path).outcome == service.REFUSED  # and only once


def test_a_held_message_is_not_written_down_as_a_failed_send(flag, seeded_db_path, log):
    from pm.approval.audit import audit_trail

    pid = brief(seeded_db_path)
    ProposalStore(seeded_db_path).approve(pid, approver_id=APPROVER)
    press(flag)

    service.send_approved(pid, publisher=log, policy=POLICY, db_path=seeded_db_path)

    assert "proposal.send_failed" not in [e["action"] for e in audit_trail(pid, db_path=seeded_db_path).events]


def test_an_approved_reminder_is_held_too(flag, seeded_db_path, log):
    pid = ProposalStore(seeded_db_path).create(
        type=NUDGE_PROPOSAL_TYPE, payload={"recipient_id": "wei.chen", "target_channel": "wei.chen", "content": "A reminder."},
        original_model_output={}, source_refs=[], idempotency_key="nudge-1",
    ).id
    ProposalStore(seeded_db_path).approve(pid, approver_id=service.AUTO_APPROVER)
    press(flag)

    held = service.send_approved(pid, publisher=log, policy=POLICY, db_path=seeded_db_path, now=NOW)

    assert held.outcome == service.HELD_BY_KILL_SWITCH and status(seeded_db_path, pid) == APPROVED and log.read_log() == []


# --- the system approving ---------------------------------------------------------------------------------------------------------


def test_an_unattended_brief_is_not_approved_while_pressed_and_waits_for_a_person(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)
    press(flag)

    held = service.auto_approve_and_send(pid, publisher=log, policy=AUTO, db_path=seeded_db_path)

    assert held.outcome == service.HELD_BY_KILL_SWITCH
    assert status(seeded_db_path, pid) == PENDING and log.read_log() == []


def test_an_unattended_brief_goes_as_before_when_the_switch_is_not_pressed(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)

    sent = service.auto_approve_and_send(pid, publisher=log, policy=AUTO, db_path=seeded_db_path)

    assert sent.outcome == service.SENT and len(log.read_log()) == 1


# --- cards ------------------------------------------------------------------------------------------------------------------------


def test_no_card_is_handed_out_while_pressed_and_each_is_handed_out_once_released(flag, seeded_db_path):
    first, second = brief(seeded_db_path, 1), brief(seeded_db_path, 2)
    press(flag)

    assert cards.handle_claim_new({}, db_path=seeded_db_path) == {"approvals": []}
    flag.unlink()

    handed = [a["proposal_id"] for a in cards.handle_claim_new({}, db_path=seeded_db_path)["approvals"]]
    assert handed == [first, second]  # nothing was marked as handed out while it was held
    assert cards.handle_claim_new({}, db_path=seeded_db_path) == {"approvals": []}


def test_the_claim_itself_is_not_held_only_the_endpoint_that_hands_cards_to_the_flow(flag, seeded_db_path):
    """The list a person reads on the approval page is not a post, so it stays; only what the flow collects to post is held."""
    brief(seeded_db_path)
    press(flag)

    assert len(cards.handle_list_pending({}, db_path=seeded_db_path)["approvals"]) == 1
    assert len(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == 1


# --- what is not a post -----------------------------------------------------------------------------------------------------------


def test_a_risk_log_proposal_is_approved_and_written_while_pressed_because_it_posts_nothing(flag, seeded_db_path, tmp_path):
    """Writes to the risk log go to this test's own copy of the frozen file (tests/unit/conftest.py), never to risk_log/risks.csv."""
    from pm.risk.gaps import find_gaps
    from pm.risk.proposals import RISK_PROPOSAL_TYPE, detect_and_propose
    from pm.risk.scripted import ScriptedRiskGateway
    from pm.seed.build import ANCHOR_DATE
    from pm.state.snapshot import build_current_snapshot

    snapshot = build_current_snapshot(seeded_db_path, taken_at=f"{ANCHOR_DATE.isoformat()}T12:00:00+00:00", tz_name="Asia/Colombo")
    detect_and_propose(snapshot, ScriptedRiskGateway(find_gaps(snapshot)), db_path=seeded_db_path)
    store = ProposalStore(seeded_db_path)
    proposal = next(p for p in store.list_by_status(PENDING) if p.type == RISK_PROPOSAL_TYPE)
    press(flag)

    result = service.approve_and_send(proposal.id, approver_id=APPROVER, policy=POLICY, severity="High", db_path=seeded_db_path)

    assert result.outcome == service.APPLIED_OUTCOME and store.get(proposal.id).status == APPLIED


# --- what the switch held goes out by itself once it is released ------------------------------------------------------------------


def held_brief(flag, db, log, n: int = 1) -> str:
    pid = brief(db, n)
    press(flag)
    held = service.auto_approve_and_send(pid, publisher=log, policy=AUTO, db_path=db)
    assert held.outcome == service.HELD_BY_KILL_SWITCH and status(db, pid) == PENDING
    return pid


def test_a_brief_the_switch_held_is_sent_once_after_release(flag, seeded_db_path, log):
    pid = held_brief(flag, seeded_db_path, log)
    assert service.send_held(db_path=seeded_db_path, publisher=log, policy=AUTO) == [] and log.read_log() == []  # still pressed
    flag.unlink()

    (sent,) = service.send_held(db_path=seeded_db_path, publisher=log, policy=AUTO)

    assert sent.outcome == service.SENT and status(seeded_db_path, pid) == APPLIED and len(log.read_log()) == 1
    assert service.send_held(db_path=seeded_db_path, publisher=log, policy=AUTO) == [] and len(log.read_log()) == 1


def test_a_brief_held_on_an_earlier_day_is_not_made_up(flag, seeded_db_path, log):
    pid = held_brief(flag, seeded_db_path, log)
    flag.unlink()

    later = datetime.now(timezone.utc) + timedelta(days=1)

    assert service.send_held(db_path=seeded_db_path, publisher=log, policy=AUTO, now=later) == []
    assert status(seeded_db_path, pid) == PENDING and log.read_log() == []


def test_what_the_switch_never_held_is_left_alone(flag, seeded_db_path, log):
    pid = brief(seeded_db_path)

    assert service.send_held(db_path=seeded_db_path, publisher=log, policy=AUTO) == []
    assert status(seeded_db_path, pid) == PENDING
