"""PM-26: P1's outcome record becomes two batched proposal sets, tracker updates or creations and risk-log entries,
each item carrying the channel and the message that justify it.

The rules are plain Python, no model (the record's lines are already grounded by P1):

  tracker batch   a line naming a tracker item that exists  -> a comment on that item, tagged with where it came from
                  a blocker naming no item at all           -> a new item to track it (status blocked, no assignee, never guessed)
  risk batch      a blocker naming an item with no open risk-log entry -> a risk entry for it (owner only if the tracker has one)
                  a blocker naming no item                             -> a risk entry with no item
  neither         a line naming an item the tracker does not have, or an update/decision/question naming none: skipped, with the reason

Consuming a record writes nothing to the tracker or the risk log: the two batches are proposals, approved by a person like every other.
Approving the risk batch writes its entries to the risk log (tests/unit/test_risk_approval.py); approving the tracker batch writes the
items and comments to the tracker (tests/unit/test_tracker_approval.py).
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, REJECTED, ProposalStore

from pm.adapters.azure_devops_tracker import AzureDevOpsTracker
from pm.adapters.jira_tracker import JiraTracker
from pm.adapters.risk_log import RiskLogMock
from pm.adapters.tracker import TrackerMock
from pm.approval import service
from pm.channel.batches import (
    CHANNEL_RISK_PROPOSAL_TYPE,
    CHANNEL_TRACKER_PROPOSAL_TYPE,
    TrackerView,
    consume,
    plan_batches,
)
from pm.channel.record import load_record
from pm.item_keys import ItemKeys

CHANNEL = "19:proj-gamma@thread.tacv2"


def record_dict(**overrides) -> dict:
    data = {
        "schema_version": "1.0", "channel_id": CHANNEL, "channel_display_name": "Project Gamma", "date": "2026-09-18",
        "allowlisted": True, "roster": ["wei.chen"], "generated_at": "2026-09-18T11:30:00+00:00",
        "updates": [
            {"message_id": "m1", "text": "PM-016 export bug is fixed and in review.", "quote": "export bug is fixed"},
            {"message_id": "m2", "text": "Wrote the new retry tests.", "quote": None},  # names no item
        ],
        "decisions": [{"message_id": "m3", "text": "We will keep the five minute poll.", "quote": None}],  # names no item
        "blockers": [
            {"message_id": "m4", "text": "PM-014 is still blocked on the staging migration.", "quote": None},  # blocked, no risk entry
            {"message_id": "m5", "text": "PM-023 is still blocked, the vendor has not replied.", "quote": None},  # blocked, has RISK-001
            {"message_id": "m6", "text": "The adapter payload shape is undocumented.", "quote": None},  # names no item
            {"message_id": "m7", "text": "PM-999 is blocked on a vendor.", "quote": None},  # an item the tracker does not have
        ],
        "questions": [{"message_id": "m8", "text": "Does PM-016 need a design review?", "quote": None}],
        "participation": [],
    }
    data.update(overrides)
    return data


@pytest.fixture()
def world(seeded_db_path, tmp_path):
    class World:
        db = seeded_db_path
        tmp = tmp_path
        view = TrackerView.from_adapters(TrackerMock(db_path=seeded_db_path), RiskLogMock(db_path=seeded_db_path))

        @staticmethod
        def file(data=None, name="2026-09-18.json") -> Path:
            path = tmp_path / name
            path.write_text(json.dumps(data if data is not None else record_dict()), encoding="utf-8")
            return path

        @staticmethod
        def consume(data=None, **kw):
            return consume(World.file(data), World.view, db_path=World.db, **kw)

    return World


def _plan(world, data=None):
    return plan_batches(load_record(world.file(data)), world.view)


# --- the plan ---------------------------------------------------------------------------------------------------------------


def test_a_line_naming_an_existing_item_becomes_a_comment_on_it(world):
    plan = _plan(world)

    comments = [i for i in plan.tracker_items if i["kind"] == "comment"]
    assert sorted((c["item_id"], c["reference"]["message_id"], c["reference"]["section"]) for c in comments) == [
        ("PM-014", "m4", "blocker"), ("PM-016", "m1", "update"), ("PM-016", "m8", "question"), ("PM-023", "m5", "blocker"),
    ]
    first = next(c for c in comments if c["reference"]["message_id"] == "m1")
    assert "PM-016 export bug is fixed and in review." in first["body"] and "Project Gamma" in first["body"] and "2026-09-18" in first["body"]
    assert first["tags"] == ["from-channel", "update"]


def test_a_blocker_naming_no_item_becomes_a_new_item_with_nobody_assigned(world):
    plan = _plan(world)

    (created,) = [i for i in plan.tracker_items if i["kind"] == "create"]
    assert created["reference"]["message_id"] == "m6" and created["status"] == "blocked"
    assert created["title"].startswith("The adapter payload shape is undocumented")
    assert created["assignee_id"] is None  # never guessed
    assert created["sprint_id"] == "sprint-13"  # the sprint that covers the day, from the tracker


def test_a_blocker_on_an_item_with_no_open_risk_entry_becomes_a_risk_entry_with_the_trackers_owner(world):
    plan = _plan(world)

    entries = {(i["related_item_id"], i["reference"]["message_id"]): i for i in plan.risk_items}
    assert set(entries) == {("PM-014", "m4"), (None, "m6"), (None, "m7")}  # PM-023 already has RISK-001; PM-999 is unknown
    assert entries[("PM-014", "m4")]["suggested_owner"] == "olivia.dupree"  # PM-014's assignee in the tracker
    assert entries[(None, "m6")]["suggested_owner"] is None
    assert "severity" not in entries[("PM-014", "m4")]  # not guessed: the lead sets it


def test_what_is_skipped_is_listed_with_the_reason(world):
    plan = _plan(world)

    reasons = {(s["set"], s["message_id"]): s["reason"] for s in plan.skipped}
    assert "PM-999" in reasons[("tracker", "m7")] and "not in the tracker" in reasons[("tracker", "m7")]
    assert ("risk", "m7") not in reasons  # the blocker is still recorded, with no ticket
    assert "RISK-001" in reasons[("risk", "m5")] and "already" in reasons[("risk", "m5")]
    assert "names no tracker item" in reasons[("tracker", "m2")] and ("tracker", "m3") in reasons


def test_in_a_channel_shared_between_projects_a_blocker_naming_no_item_is_nobodys(world):
    plan = plan_batches(load_record(world.file()), replace(world.view, takes_unnamed=False))

    assert not [i for i in plan.risk_items if i["related_item_id"] is None]
    assert not [i for i in plan.tracker_items if i["kind"] == "create"]
    assert any("more than one project" in s["reason"] for s in plan.skipped)


def test_every_item_in_both_batches_carries_the_channel_and_message_that_justify_it(world):
    plan = _plan(world)

    items = [*plan.tracker_items, *plan.risk_items]
    assert items
    for item in items:
        ref = item["reference"]
        assert ref["channel_id"] == CHANNEL and ref["channel_display_name"] == "Project Gamma" and ref["date"] == "2026-09-18"
        assert ref["message_id"] and ref["ref"] == f"teams:{CHANNEL}:{ref['message_id']}"
        assert item["fingerprint"]


def test_the_same_record_always_plans_the_same_items(world):
    assert _plan(world) == _plan(world)


def test_a_line_naming_two_items_comments_on_each(world):
    data = record_dict(updates=[{"message_id": "m1", "text": "PM-016 and PM-009 were both reviewed today.", "quote": None}])

    plan = _plan(world, data)

    assert sorted(i["item_id"] for i in plan.tracker_items if i["kind"] == "comment" and i["reference"]["message_id"] == "m1") == ["PM-009", "PM-016"]


def test_a_day_no_sprint_covers_still_plans_the_item_with_no_sprint(world):
    plan = _plan(world, record_dict(date="2025-01-01"))

    (created,) = [i for i in plan.tracker_items if i["kind"] == "create"]
    assert created["sprint_id"] is None


def test_several_lines_from_one_message_are_one_item_not_one_each(world):
    """P1 splits a long message into several grounded lines; the reference is the message, so the batch proposes it once."""
    data = record_dict(
        updates=[], decisions=[], questions=[],
        blockers=[
            {"message_id": "m6", "text": "The adapter payload shape is undocumented.", "quote": "payload shape"},
            {"message_id": "m6", "text": "The adapter work is parked until it is provided.", "quote": "parked"},
            {"message_id": "m4", "text": "PM-014 is blocked on the staging migration.", "quote": None},
            {"message_id": "m4", "text": "Nobody has said when the migration will run.", "quote": None},
        ],
    )

    plan = _plan(world, data)

    (created,) = [i for i in plan.tracker_items if i["kind"] == "create"]
    assert created["reference"]["message_id"] == "m6" and created["reference"]["quote"] == "payload shape"
    assert created["source_text"] == "The adapter payload shape is undocumented. The adapter work is parked until it is provided."
    (comment,) = [i for i in plan.tracker_items if i["kind"] == "comment"]
    assert comment["item_id"] == "PM-014" and "Nobody has said when the migration will run." in comment["body"]
    assert sorted(i["reference"]["message_id"] for i in plan.risk_items) == ["m4", "m6"]


def test_one_message_that_is_both_an_update_and_a_blocker_is_two_items(world):
    data = record_dict(
        updates=[{"message_id": "m1", "text": "PM-016 export bug is fixed.", "quote": None}], decisions=[], questions=[],
        blockers=[{"message_id": "m1", "text": "PM-016 still needs a design review.", "quote": None}],
    )

    plan = _plan(world, data)

    assert sorted(i["reference"]["section"] for i in plan.tracker_items) == ["blocker", "update"]


def test_a_blocker_with_a_wrong_ticket_number_is_a_risk_with_no_ticket_and_no_new_item(world):
    data = record_dict(updates=[], decisions=[], questions=[], blockers=[{"message_id": "m7", "text": "PM-999 is blocked on a vendor.", "quote": None}])

    plan = _plan(world, data)

    (risk,) = plan.risk_items
    assert risk["related_item_id"] is None and "PM-999" in risk["description"]
    assert plan.tracker_items == []


def test_a_wrong_ticket_number_does_not_swallow_another_blocker_in_the_same_message(world):
    data = record_dict(
        updates=[], decisions=[], questions=[],
        blockers=[
            {"message_id": "m1", "text": "PM-999 cannot be found.", "quote": None},
            {"message_id": "m1", "text": "I have no access to the staging environment.", "quote": None},
        ],
    )

    plan = _plan(world, data)

    assert sorted(r["description"] for r in plan.risk_items) == ["I have no access to the staging environment.", "PM-999 cannot be found."]
    assert [i["source_text"] for i in plan.tracker_items] == ["I have no access to the staging environment."]


def test_in_a_shared_channel_a_wrong_ticket_number_is_still_nobodys(world):
    plan = plan_batches(load_record(world.file()), replace(world.view, takes_unnamed=False))

    assert "PM-999" in {(s["set"], s["message_id"]): s["reason"] for s in plan.skipped}[("risk", "m7")]


@pytest.mark.parametrize("typed", ["pm-014", "Pm-014", "PM\u2010014", "PM\u2011014", "PM\u2013014", "PM\u2212014"])
def test_a_ticket_typed_in_small_letters_or_with_another_dash_is_that_ticket(world, typed):
    data = record_dict(updates=[{"message_id": "m1", "text": f"Still on {typed} today.", "quote": None}], decisions=[], questions=[], blockers=[])

    plan = plan_batches(load_record(world.file(data)), replace(world.view, keys=ItemKeys(("PM",))))

    assert [i["item_id"] for i in plan.tracker_items] == ["PM-014"]


@pytest.mark.parametrize("typed", ["pm014", "PM 014", "XPM-014", "PM-014-x", "PM\u2014014"])
def test_the_dash_is_still_needed_and_a_longer_word_names_nothing(typed):
    assert ItemKeys(("PM",)).find_typed(f"on {typed} today") == []


def test_typed_text_is_read_strictly_when_the_trackers_projects_are_not_known():
    assert ItemKeys().find_typed("on covid-19 and PM-014") == ItemKeys().find("on covid-19 and PM-014")


# --- the two proposals ------------------------------------------------------------------------------------------------------


def test_consuming_a_record_proposes_two_batches_and_writes_nothing_else(world):
    before = _counts(world.db)

    result = world.consume()

    assert result.refused is None
    tracker, risk = ProposalStore(world.db).get(result.tracker.proposal_id), ProposalStore(world.db).get(result.risk.proposal_id)
    assert (tracker.type, tracker.status) == (CHANNEL_TRACKER_PROPOSAL_TYPE, PENDING)
    assert (risk.type, risk.status) == (CHANNEL_RISK_PROPOSAL_TYPE, PENDING)
    assert len(tracker.payload["items"]) == 5 and len(risk.payload["items"]) == 3
    assert tracker.payload["channel_id"] == CHANNEL and tracker.payload["date"] == "2026-09-18" and tracker.payload["record_schema_version"] == "1.0"
    assert f"teams:{CHANNEL}:m4" in tracker.source_refs and f"teams:{CHANNEL}:m6" in risk.source_refs
    assert tracker.original_model_output["items"] == tracker.payload["items"]  # what was proposed, kept as it was
    after = _counts(world.db)
    assert {k: after[k] - before[k] for k in after} == {"items": 0, "comments": 0, "risks": 0, "proposals": 2, "commitments": 0}


def test_a_tracker_that_is_only_read_gets_no_tracker_batch_and_the_risk_batch_is_made_as_usual(world):
    result = consume(world.file(), replace(world.view, writable=False), db_path=world.db)

    assert (result.tracker.proposal_id, result.tracker.items) == (None, 0)
    risk = ProposalStore(world.db).get(result.risk.proposal_id)
    assert risk.status == PENDING and len(risk.payload["items"]) == 3
    reasons = [s["reason"] for s in result.skipped if s["set"] == "tracker"]
    assert reasons.count("the tracker is read-only here, so no change to it is proposed") == 5


def test_the_operator_can_have_tracker_batches_even_while_the_tracker_is_only_read(world, monkeypatch):
    monkeypatch.setenv("PM_PROPOSE_TRACKER_WHEN_READ_ONLY", "1")

    result = consume(world.file(), replace(world.view, writable=False), db_path=world.db)

    tracker = ProposalStore(world.db).get(result.tracker.proposal_id)
    assert tracker.status == PENDING and len(tracker.payload["items"]) == 5
    assert not [s for s in result.skipped if s["set"] == "tracker" and "read-only" in s["reason"]]


@pytest.mark.parametrize("text", ["", "0", "true", "yes"])
def test_only_an_exact_one_proposes_tracker_batches_for_a_read_only_tracker(world, monkeypatch, text):
    monkeypatch.setenv("PM_PROPOSE_TRACKER_WHEN_READ_ONLY", text)

    result = consume(world.file(), replace(world.view, writable=False), db_path=world.db)

    assert result.tracker.proposal_id is None


def test_a_read_only_tracker_is_proposed_only_the_changes_it_can_still_take(world):
    """As Jira is: comments in a named project, and nothing that creates."""
    view = replace(world.view, writable=False, can_write=lambda kind, item_id: kind == "comment")

    result = consume(world.file(), view, db_path=world.db)

    tracker = ProposalStore(world.db).get(result.tracker.proposal_id)
    assert tracker.payload["items"] and {i["kind"] for i in tracker.payload["items"]} == {"comment"}
    skipped = [s for s in result.skipped if s["set"] == "tracker" and "read-only" in s["reason"]]
    assert len(tracker.payload["items"]) + len(skipped) == 5


@pytest.mark.parametrize(("named", "kind", "item", "written"), [
    ("DEB", "comment", "DEB-1", True),
    ("DEB", "create", None, False),
    ("DEB", "comment", "FSP-1", False),
    ("", "comment", "DEB-1", False),
])
def test_jira_can_be_written_only_as_a_comment_in_a_named_project(named, kind, item, written):
    tracker = JiraTracker.__new__(JiraTracker)
    tracker._s = type("S", (), {"comment_projects": tuple(filter(None, [named]))})()

    assert tracker.can_write(kind, item) is written


def test_the_real_trackers_are_only_read_and_the_local_one_is_written():
    assert (JiraTracker.writable, AzureDevOpsTracker.writable, TrackerMock.writable) == (False, False, True)


def test_approving_the_tracker_batch_writes_to_the_tracker_and_nowhere_else(world):
    result = world.consume()
    assert CHANNEL_TRACKER_PROPOSAL_TYPE in service.EXECUTABLE_TYPES and CHANNEL_TRACKER_PROPOSAL_TYPE not in service.MESSAGE_TYPES
    policy = service.ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}))
    before = _counts(world.db)

    approved = service.approve_and_send(result.tracker.proposal_id, approver_id="sharon.silva", publisher=None, policy=policy, db_path=world.db)

    after = _counts(world.db)
    assert approved.outcome == service.APPLIED_OUTCOME and ProposalStore(world.db).get(result.tracker.proposal_id).status == "applied"
    # one new item (the blocker that names none), and its four comments plus the note saying where the item came from; the risk log is untouched
    assert {k: after[k] - before[k] for k in after} == {"items": 1, "comments": 5, "risks": 0, "proposals": 0, "commitments": 0}


def test_approving_the_risk_batch_is_the_one_step_that_writes_to_the_risk_log(world):
    result = world.consume()
    assert CHANNEL_RISK_PROPOSAL_TYPE in service.EXECUTABLE_TYPES
    policy = service.ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}))
    before = _counts(world.db)

    approved = service.approve_and_send(result.risk.proposal_id, approver_id="sharon.silva", severity="high", publisher=None, policy=policy,
                                        db_path=world.db)

    after = _counts(world.db)
    assert approved.outcome == service.APPLIED_OUTCOME
    assert {k: after[k] - before[k] for k in after} == {"items": 0, "comments": 0, "risks": 3, "proposals": 0, "commitments": 0}


def test_reading_the_same_record_again_proposes_nothing_new(world):
    first = world.consume()

    again = world.consume()

    assert again.tracker.created is False and again.risk.created is False
    assert (again.tracker.proposal_id, again.risk.proposal_id) == (first.tracker.proposal_id, first.risk.proposal_id)
    assert _counts(world.db)["proposals"] == 2


def test_a_rejected_item_is_not_proposed_again(world):
    first = world.consume()
    policy = service.ApprovalPolicy(approver_ids=frozenset({"sharon.silva"}))
    service.reject(first.risk.proposal_id, approver_id="sharon.silva", reason="not a risk", policy=policy, db_path=world.db)
    assert ProposalStore(world.db).get(first.risk.proposal_id).status == REJECTED

    again = world.consume()

    assert again.risk.proposal_id is None and again.risk.created is False and again.risk.remembered == 3
    assert _counts(world.db)["proposals"] == 2


def test_a_regenerated_record_proposes_only_what_is_new(world):
    world.consume()
    data = record_dict()
    data["blockers"].append({"message_id": "m9", "text": "PM-015 is blocked waiting for the vendor.", "quote": None})

    again = world.consume(data)

    new_tracker = ProposalStore(world.db).get(again.tracker.proposal_id)
    assert again.tracker.created and [i["reference"]["message_id"] for i in new_tracker.payload["items"]] == ["m9"]
    assert [i["reference"]["message_id"] for i in ProposalStore(world.db).get(again.risk.proposal_id).payload["items"]] == ["m9"]
    assert again.tracker.remembered == 5


def test_a_line_whose_wording_changed_is_proposed_again_and_says_what_it_replaces(world):
    first = world.consume()
    data = record_dict()
    data["blockers"][2]["text"] = "The adapter payload shape is still undocumented after a second request."

    again = world.consume(data)

    item = ProposalStore(world.db).get(again.risk.proposal_id).payload["items"][0]
    assert again.risk.created and item["reference"]["message_id"] == "m6"
    assert item["changed_since"]["earlier_proposal_id"] == first.risk.proposal_id
    assert item["changed_since"]["earlier_text"] == "The adapter payload shape is undocumented."


def test_a_dry_run_plans_and_proposes_nothing(world):
    before = _counts(world.db)

    result = world.consume(dry_run=True)

    assert result.tracker.proposal_id is None and result.tracker.items == 5 and result.risk.items == 3
    assert _counts(world.db) == before


def test_a_record_that_is_not_cleared_gives_zero_proposals_and_one_logged_refusal(world):
    before = _counts(world.db)

    result = world.consume(record_dict(allowlisted=False))

    assert result.refused.code == "not_allowlisted" and result.tracker is None and result.risk is None
    assert _counts(world.db) == before
    conn = sqlite3.connect(world.db)
    rows = conn.execute("SELECT action, entity_type, details FROM audit WHERE entity_type = 'outcome_record'").fetchall()
    assert len(rows) == 1 and rows[0][0] == "record.refused" and json.loads(rows[0][2])["code"] == "not_allowlisted"


def test_a_record_with_nothing_to_propose_creates_no_empty_batch(world):
    quiet = record_dict(updates=[], decisions=[], blockers=[], questions=[])

    result = world.consume(quiet)

    assert result.tracker.proposal_id is None and result.tracker.items == 0 and result.risk.items == 0
    assert _counts(world.db)["proposals"] == 0


def _counts(db) -> dict:
    conn = sqlite3.connect(db)
    return {
        "items": conn.execute("SELECT COUNT(*) FROM items").fetchone()[0],
        "comments": conn.execute("SELECT COUNT(*) FROM item_comments").fetchone()[0],
        "risks": conn.execute("SELECT COUNT(*) FROM risks").fetchone()[0],
        "proposals": conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0],
        "commitments": conn.execute("SELECT COUNT(*) FROM commitments").fetchone()[0],
    }


# --- titles read as sentences ---------------------------------------------------------------------------------------------------------------

REAL_LINES = {
    "The author attempted to hit the staging mirror for an end-to-end check and was rejected, which they believe is due to the service key having "
    "been rotated sometime last week without notification.": "The author attempted to hit the staging mirror for an end-to-end check and was rejected",
    "The adapter on the copilot studio side requires a payload shape that has not been documented, and the author has asked twice without receiving "
    "a reply.": "The adapter on the copilot studio side requires a payload shape that has not been documented",
    "The author is seeing a recurring 403 Forbidden error — code=Forbidden, message=\"Insufficient privileges to complete the operation\" — at "
    "ChannelMessage.Send, which started around 11 despite the same token having worked at 9.": "The author is seeing a recurring 403 Forbidden error",
    "The full unit suite passes except for one test that fails only when the full suite runs together but passes in isolation, which the author "
    "attributes to environment leaking in from somewhere.": "The full unit suite passes except for one test that fails only when the full suite runs together but passes in isolation",
}


@pytest.mark.parametrize(("line", "title"), list(REAL_LINES.items()))
def test_a_long_line_becomes_a_title_that_ends_where_the_sentence_or_a_clause_does(line, title):
    from pm.channel.batches import _title

    assert _title(line) == title
    assert "..." not in _title(line) and "…" not in _title(line) and title in line  # nothing added, nothing reworded


def test_a_short_line_is_its_own_title_and_a_long_one_with_no_break_is_cut_at_a_word():
    from pm.channel.batches import _TITLE_CHARS, _title

    assert _title("Short one.") == "Short one."
    unbroken = " ".join(["word"] * 60)
    cut = _title(unbroken)
    assert cut.endswith("word…") and len(cut) <= _TITLE_CHARS and unbroken.startswith(cut[:-1])


def test_a_first_sentence_that_fits_is_the_title_without_its_full_stop():
    from pm.channel.batches import _title

    assert _title("The deploy to staging failed on the migration step. " + "Then more words follow. " * 6) == "The deploy to staging failed on the migration step"


# --- the items a line names are found by the trackers own ids ---------------------------------------------------------------------


def _jira_view():
    from pm.channel.batches import ItemFacts
    from pm.item_keys import ItemKeys

    return TrackerView(items={"RSA-91": ItemFacts("blocked", None), "CAG-241": ItemFacts("in_progress", "ana")}, keys=ItemKeys(("RSA", "CAG")))


def _jira_record(world, **lines):
    data = record_dict(**{"updates": [], "decisions": [], "blockers": [], "questions": [], **lines})
    return load_record(world.file(data))


def test_a_line_naming_a_jira_item_becomes_a_comment_on_it(world):
    plan = plan_batches(_jira_record(world, updates=[{"message_id": "j1", "text": "RSA-91 is fixed and in review.", "quote": None}]), _jira_view())

    assert [(c["kind"], c["item_id"]) for c in plan.tracker_items] == [("comment", "RSA-91")]


def test_a_jira_item_the_tracker_does_not_have_is_named_in_the_reason(world):
    record = _jira_record(world, updates=[{"message_id": "j1", "text": "RSA-9999 is fixed.", "quote": None}])

    plan = plan_batches(record, _jira_view())

    assert plan.tracker_items == [] and any("RSA-9999" in s["reason"] for s in plan.skipped)


def test_text_that_only_looks_like_an_id_is_not_an_unknown_item(world):
    record = _jira_record(world, updates=[{"message_id": "j1", "text": "Saved as UTF-8 and RSA-91 is fixed.", "quote": None}])

    plan = plan_batches(record, _jira_view())

    assert [c["item_id"] for c in plan.tracker_items] == ["RSA-91"] and plan.skipped == []


def test_a_view_built_from_a_tracker_carries_that_trackers_ids(seeded_db_path):
    view = TrackerView.from_adapters(TrackerMock(db_path=seeded_db_path), RiskLogMock(db_path=seeded_db_path))

    assert view.keys.projects == ("PM",)
