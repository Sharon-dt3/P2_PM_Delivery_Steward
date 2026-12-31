"""A newer proposal for the same channel and kind supersedes an older one nobody decided: the older one is rejected by the system, and says what replaced it.

Only days and weeks are superseded. A risk entry, a tracker change, a nudge, a person's decision and a later day's proposal are never touched.
"""

from __future__ import annotations

import pytest
from spine.approval.proposals import APPROVED, PENDING, REJECTED, ProposalStore

from pm.approval import proposals
from pm.approval.audit import audit_trail
from pm.approval.supersede import SUPERSEDER, supersede_older

CHANNEL = "19:one@thread.tacv2"
OTHER = "19:two@thread.tacv2"


def make(db, type_: str, day: str, channel: str = CHANNEL, **payload):
    return ProposalStore(db).create(
        type=type_, payload={"target_channel": channel, "local_date": day, "content": "text", **payload},
        original_model_output={"content": "text"}, source_refs=[], idempotency_key=f"{type_}:{channel}:{day}:{sorted(payload.items())}",
    )


def status(db, proposal) -> str:
    return ProposalStore(db).get(proposal.id).status


@pytest.mark.parametrize(
    "kind", [proposals.BRIEF_PROPOSAL_TYPE, proposals.EOD_PROPOSAL_TYPE, proposals.WEEKLY_PUBLISH_PROPOSAL_TYPE, proposals.WEEKLY_REPORT_PROPOSAL_TYPE]
)
def test_a_later_day_supersedes_an_earlier_one_nobody_decided(seeded_db_path, kind):
    old = make(seeded_db_path, kind, "2026-12-18")
    new = make(seeded_db_path, kind, "2026-12-19")

    done = supersede_older(new, db_path=seeded_db_path)

    assert done == [old.id]
    assert status(seeded_db_path, old) == REJECTED
    assert status(seeded_db_path, new) == PENDING
    assert ProposalStore(seeded_db_path).get(old.id).approver_id == SUPERSEDER


def test_the_audit_says_what_replaced_it(seeded_db_path):
    old = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-18")
    new = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19")

    supersede_older(new, db_path=seeded_db_path)

    event = [e for e in audit_trail(old.id, db_path=seeded_db_path).events if e["action"] == "proposal.superseded"]
    assert len(event) == 1 and event[0]["actor"] == SUPERSEDER
    assert event[0]["details"]["superseded_by"] == new.id


def test_an_earlier_proposal_does_not_supersede_a_later_one(seeded_db_path):
    later = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19")
    earlier = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-18")

    assert supersede_older(earlier, db_path=seeded_db_path) == []
    assert status(seeded_db_path, later) == PENDING


def test_the_same_day_is_not_older(seeded_db_path):
    first = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19")
    same = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19", extra="x")

    assert supersede_older(same, db_path=seeded_db_path) == []
    assert status(seeded_db_path, first) == PENDING


def test_another_channel_or_another_kind_is_left_alone(seeded_db_path):
    other_channel = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-18", OTHER)
    other_type = make(seeded_db_path, proposals.EOD_PROPOSAL_TYPE, "2026-12-18")
    tracker_summary = make(seeded_db_path, proposals.EOD_PROPOSAL_TYPE, "2026-12-18", kind="tracker delta")
    new = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19")

    assert supersede_older(new, db_path=seeded_db_path) == []
    assert {status(seeded_db_path, p) for p in (other_channel, other_type, tracker_summary)} == {PENDING}


def test_a_tracker_delta_summary_supersedes_only_an_older_tracker_delta_summary(seeded_db_path):
    old_delta = make(seeded_db_path, proposals.EOD_PROPOSAL_TYPE, "2026-12-18", kind="tracker delta")
    old_summary = make(seeded_db_path, proposals.EOD_PROPOSAL_TYPE, "2026-12-18")
    new_delta = make(seeded_db_path, proposals.EOD_PROPOSAL_TYPE, "2026-12-19", kind="tracker delta")

    assert supersede_older(new_delta, db_path=seeded_db_path) == [old_delta.id]
    assert status(seeded_db_path, old_summary) == PENDING


def test_what_a_person_already_decided_is_left_exactly_as_it_is(seeded_db_path):
    decided = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-17")
    ProposalStore(seeded_db_path).approve(decided.id, approver_id="sharon")
    new = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19")

    assert supersede_older(new, db_path=seeded_db_path) == []
    assert status(seeded_db_path, decided) == APPROVED


@pytest.mark.parametrize("kind", ["risk_log_entry", "channel_risk_entries", "channel_tracker_changes", "commitment_nudge", "commitment_escalation"])
def test_things_about_an_item_and_not_a_day_are_never_superseded(seeded_db_path, kind):
    old = make(seeded_db_path, kind, "2026-12-18")
    new = make(seeded_db_path, kind, "2026-12-19")

    assert supersede_older(new, db_path=seeded_db_path) == []
    assert status(seeded_db_path, old) == PENDING


def test_a_proposal_without_a_date_is_never_taken_to_be_old(seeded_db_path):
    undated = ProposalStore(seeded_db_path).create(
        type=proposals.BRIEF_PROPOSAL_TYPE, payload={"target_channel": CHANNEL, "content": "x"},
        original_model_output={}, source_refs=[], idempotency_key="undated",
    )
    new = make(seeded_db_path, proposals.BRIEF_PROPOSAL_TYPE, "2026-12-19")

    assert supersede_older(new, db_path=seeded_db_path) == []
    assert status(seeded_db_path, undated) == PENDING


def test_making_the_weekly_draft_supersedes_last_weeks_through_the_job_path(seeded_db_path):
    old, _ = proposals.propose_weekly_report(text="t", figures=[], snapshots={}, week_ending="2026-12-11", db_path=seeded_db_path)
    new, created = proposals.propose_weekly_report(text="t", figures=[], snapshots={}, week_ending="2026-12-18", db_path=seeded_db_path)

    assert created and status(seeded_db_path, old) == REJECTED and status(seeded_db_path, new) == PENDING
    again, created_again = proposals.propose_weekly_report(text="t", figures=[], snapshots={}, week_ending="2026-12-18", db_path=seeded_db_path)
    assert (again.id, created_again) == (new.id, False)


def test_the_channel_brief_path_also_sets_an_older_waiting_brief_aside(seeded_db_path):
    """The morning brief and evening summary that run live are made here, not by the propose functions above."""
    from pm.channelbrief.facts import MORNING
    from pm.channelbrief.proposal import propose_with_tracker

    def brief(local_date):
        proposal, created = propose_with_tracker(
            MORNING, f"Morning brief for {local_date}", section=None, facts=None, channel_id="channel-a", channel_name="A",
            local_date=local_date, db_path=seeded_db_path,
        )
        assert created
        return proposal

    old = brief("2026-10-01")
    new = brief("2026-10-02")

    store = ProposalStore(seeded_db_path)
    assert store.get(old.id).status == REJECTED
    assert store.get(old.id).approver_id == SUPERSEDER
    assert store.get(new.id).status == PENDING
