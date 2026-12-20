"""Each pending proposal gets its card in Teams ONCE, however often a flow asks.

A flow that runs on a timer must not post the same unanswered cards every cycle. /claim_new_approvals hands out only the proposals no card has been
sent for, and records that it did, in the transaction that decided it was due. An undecided one is handed out again only after the resend window.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from spine.approval.proposals import ProposalStore

from pm.api import copilot_studio_api as api
from pm.approval import cards, service
from pm.approval.audit import audit_trail
from pm.approval.card_delivery import CARD_SENT, claim_new_approvals

APPROVERS = service.ApprovalPolicy(approver_ids=frozenset({"sharon"}))
NOW = datetime(2026, 10, 8, 6, 0, tzinfo=timezone.utc)


def make(db, n: int) -> str:
    return ProposalStore(db).create(
        type="morning_brief_publish", payload={"target_channel": f"19:c{n}@thread.tacv2", "local_date": "2026-10-08", "content": f"Brief {n}"},
        original_model_output={"content": f"Brief {n}"}, source_refs=[], idempotency_key=f"brief-{n}",
    ).id


def ids(approvals) -> list[str]:
    return [a.proposal_id for a in approvals]


def test_a_first_call_hands_out_every_pending_proposal_oldest_first_and_a_second_hands_out_none(seeded_db_path):
    first, second = make(seeded_db_path, 1), make(seeded_db_path, 2)

    one = claim_new_approvals(db_path=seeded_db_path, now=NOW)
    two = claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(minutes=5))

    assert ids(one) == [first, second] and two == []


def test_only_the_proposal_made_since_the_last_call_comes_next(seeded_db_path):
    make(seeded_db_path, 1)
    claim_new_approvals(db_path=seeded_db_path, now=NOW)
    later = make(seeded_db_path, 2)

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(minutes=5))) == [later]


def test_a_decided_proposal_is_never_handed_out(seeded_db_path):
    decided, waiting = make(seeded_db_path, 1), make(seeded_db_path, 2)
    service.reject(decided, approver_id="sharon", policy=APPROVERS, db_path=seeded_db_path)

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == [waiting]
    assert CARD_SENT not in [e["action"] for e in audit_trail(decided, db_path=seeded_db_path).events]  # and nothing is recorded as sent for it


def test_handing_out_is_recorded_in_the_audit_and_changes_nothing_else(seeded_db_path):
    pid = make(seeded_db_path, 1)

    claim_new_approvals(db_path=seeded_db_path, now=NOW)

    trail = audit_trail(pid, db_path=seeded_db_path)
    assert [(e["actor"], e["action"], e["details"]) for e in trail.events] == [("agent", CARD_SENT, {"kind": "first"})]
    assert trail.status == "pending" and trail.approver_id is None


def test_an_undecided_proposal_is_handed_out_again_only_after_the_resend_window(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_CARD_RESEND_HOURS", "24")
    pid = make(seeded_db_path, 1)
    claim_new_approvals(db_path=seeded_db_path, now=NOW)

    assert claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(hours=23, minutes=59)) == []
    again = claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(hours=24))

    assert ids(again) == [pid]
    assert [e["details"] for e in audit_trail(pid, db_path=seeded_db_path).events] == [{"kind": "first"}, {"kind": "reminder"}]
    assert claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(hours=25)) == []  # the clock restarts from the reminder


def test_reminders_can_be_turned_off(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_CARD_RESEND_HOURS", "0")
    make(seeded_db_path, 1)
    claim_new_approvals(db_path=seeded_db_path, now=NOW)

    assert claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(days=30)) == []


def test_callers_at_the_same_moment_never_get_the_same_proposal_and_none_fails(seeded_db_path):
    """Several flow runs can ask in the same instant. Each proposal must go to exactly one of them, and nobody may be turned away."""
    seen: list[str] = []
    errors: list[Exception] = []
    for round_number in range(5):
        for n in range(1, 9):
            make(seeded_db_path, round_number * 10 + n)
        got: list[list[str]] = []
        gate = threading.Barrier(6)

        def call(gate=gate, got=got):
            gate.wait()
            try:
                got.append(ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)))
            except Exception as exc:  # noqa: BLE001 - recorded and asserted on below
                errors.append(exc)

        threads = [threading.Thread(target=call) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        seen += [i for part in got for i in part]

    assert errors == []
    assert len(seen) == 40 and len(set(seen)) == 40  # every one of the forty went to exactly one caller


@pytest.fixture()
def client(seeded_db_path, monkeypatch):
    monkeypatch.setenv("PM_DB_PATH", str(seeded_db_path))
    monkeypatch.setenv("PM_COPILOT_API_KEY", "k")
    monkeypatch.setenv("PM_APPROVER_IDS", "sharon")
    with TestClient(api.app) as c:
        yield c


def test_the_api_action_needs_the_key_and_hands_out_cards_once(seeded_db_path, client):
    make(seeded_db_path, 1)

    assert client.post("/claim_new_approvals", json={}).status_code == 401
    first = client.post("/claim_new_approvals", json={}, headers={"X-API-Key": "k"}).json()["approvals"]
    second = client.post("/claim_new_approvals", json={}, headers={"X-API-Key": "k"}).json()["approvals"]

    assert len(first) == 1 and first[0]["card"]["type"] == "AdaptiveCard" and [a["title"] for a in first[0]["card"]["actions"]] == ["Approve", "Reject"]
    assert second == []


def test_listing_every_pending_proposal_still_shows_the_ones_already_handed_out(seeded_db_path, client):
    make(seeded_db_path, 1)
    client.post("/claim_new_approvals", json={}, headers={"X-API-Key": "k"})

    listed = client.post("/list_pending_approvals", json={}, headers={"X-API-Key": "k"}).json()["approvals"]

    assert len(listed) == 1  # the plain list is unchanged: it answers "what is waiting", not "what is new"


def test_the_handler_matches_the_listing_shape(seeded_db_path):
    pid = make(seeded_db_path, 1)

    claimed = cards.handle_claim_new({}, db_path=seeded_db_path)["approvals"]

    assert [a["proposal_id"] for a in claimed] == [pid] and set(claimed[0]) == {"proposal_id", "type", "target_channel", "local_date", "created_at", "summary", "card"}


def test_a_released_card_is_handed_out_again_once_and_the_audit_keeps_both_records(seeded_db_path):
    from pm.approval.card_delivery import CARD_UNSENT, release_cards

    pid = make(seeded_db_path, 1)
    claim_new_approvals(db_path=seeded_db_path, now=NOW)

    assert release_cards([pid], reason="flow run failed", db_path=seeded_db_path, now=NOW + timedelta(minutes=1)) == [pid]
    again = claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(minutes=5))
    after = claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(minutes=10))

    assert ids(again) == [pid] and after == []
    actions = [e["action"] for e in audit_trail(pid, db_path=seeded_db_path).events]
    assert [a for a in actions if a.startswith("proposal.card_")] == [CARD_SENT, CARD_UNSENT, CARD_SENT]


def test_release_leaves_decided_unknown_and_never_sent_proposals_alone(seeded_db_path):
    from pm.approval.card_delivery import CARD_UNSENT, release_cards

    decided, unsent = make(seeded_db_path, 1), make(seeded_db_path, 2)
    claim_new_approvals(db_path=seeded_db_path, now=NOW)
    service.reject(decided, approver_id="sharon", policy=APPROVERS, db_path=seeded_db_path)
    fresh = make(seeded_db_path, 3)  # no card sent yet

    released = release_cards([decided, "nope", fresh, unsent, unsent], reason="x", db_path=seeded_db_path)

    assert released == [unsent]
    for pid in (decided, fresh):
        assert CARD_UNSENT not in [e["action"] for e in audit_trail(pid, db_path=seeded_db_path).events]


# ---- the age limit: no card, first or reminder, for a proposal that has waited too long ----------------------------------------------------


def age(db, proposal_id: str, created: datetime) -> None:
    import sqlite3

    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE proposals SET created_at = ? WHERE id = ?", (created.isoformat(), proposal_id))


def test_a_proposal_older_than_the_limit_is_not_handed_out_and_nothing_is_recorded_for_it(seeded_db_path):
    old, fresh = make(seeded_db_path, 1), make(seeded_db_path, 2)
    age(seeded_db_path, old, NOW - timedelta(days=8))
    age(seeded_db_path, fresh, NOW - timedelta(days=2))

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == [fresh]
    assert CARD_SENT not in [e["action"] for e in audit_trail(old, db_path=seeded_db_path).events]


def test_the_limit_is_seven_days_to_the_moment(seeded_db_path):
    on_the_line, over = make(seeded_db_path, 1), make(seeded_db_path, 2)
    age(seeded_db_path, on_the_line, NOW - timedelta(days=7))
    age(seeded_db_path, over, NOW - timedelta(days=7, seconds=1))

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == [on_the_line]


def test_a_reminder_stops_once_the_proposal_passes_the_limit(seeded_db_path):
    pid = make(seeded_db_path, 1)
    age(seeded_db_path, pid, NOW - timedelta(days=6))
    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == [pid]  # a card on day 6
    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(hours=25))) == []  # a reminder would be on day 7 and 1 hour: past it


def test_a_reminder_still_comes_inside_the_limit(seeded_db_path):
    pid = make(seeded_db_path, 1)
    age(seeded_db_path, pid, NOW - timedelta(days=2))
    claim_new_approvals(db_path=seeded_db_path, now=NOW)

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW + timedelta(hours=25))) == [pid]


def test_a_proposal_past_the_limit_stays_pending_for_a_person_to_decide(seeded_db_path):
    pid = make(seeded_db_path, 1)
    age(seeded_db_path, pid, NOW - timedelta(days=30))

    claim_new_approvals(db_path=seeded_db_path, now=NOW)

    assert audit_trail(pid, db_path=seeded_db_path).status == "pending"
    assert [a.proposal_id for a in service.list_pending_approvals(db_path=seeded_db_path)] == [pid]  # still listed, and still decidable


def test_the_limit_is_a_setting_and_zero_turns_it_off(seeded_db_path, monkeypatch):
    pid = make(seeded_db_path, 1)
    age(seeded_db_path, pid, NOW - timedelta(days=30))
    monkeypatch.setenv("PM_CARD_MAX_AGE_DAYS", "0")

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == [pid]


def test_a_wider_limit_lets_an_older_proposal_through(seeded_db_path, monkeypatch):
    pid = make(seeded_db_path, 1)
    age(seeded_db_path, pid, NOW - timedelta(days=10))
    monkeypatch.setenv("PM_CARD_MAX_AGE_DAYS", "14")

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == [pid]


def test_a_setting_that_is_not_a_number_means_seven_days_never_no_limit(seeded_db_path, monkeypatch):
    pid = make(seeded_db_path, 1)
    age(seeded_db_path, pid, NOW - timedelta(days=30))
    monkeypatch.setenv("PM_CARD_MAX_AGE_DAYS", "never")

    assert ids(claim_new_approvals(db_path=seeded_db_path, now=NOW)) == []
