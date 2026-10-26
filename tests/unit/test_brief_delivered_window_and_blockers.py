"""'Delivered' lists only recent done items when the tracker says when they became done, and unowned blocked items are said under Blockers."""

from __future__ import annotations

from pm.adapters.risk_log import Risk
from pm.adapters.tracker import Assignee, Sprint
from pm.eval.pm12_cases import ScriptedGateway
from pm.reporting.facts import (
    DELIVERED_DAYS_WITHOUT_A_SPRINT,
    compute_morning_brief_facts,
)
from pm.reporting.morning_brief import generate_morning_brief
from pm.state.snapshot import ChannelSnapshot, NormalizedItem, ProjectSnapshot

TODAY = "2026-10-27T03:00:00+00:00"  # Tuesday 27 Oct, 08:30 in Colombo
SPRINT = Sprint(id="2", display_name="Sprint 2", start_date="2026-10-26", end_date="2026-10-30")
ANN = Assignee(id="ann", display_name="Ann")


def item(item_id, status, owner="ann", done_at=None, title=None):
    return NormalizedItem(id=item_id, title=title or f"Title {item_id}", status=status, raw_status=status, sprint_id="2", assignee_id=owner, created_at="2026-10-01", done_at=done_at)


def snapshot(items, sprints=(SPRINT,), risks=()):
    return ProjectSnapshot(taken_at=TODAY, items=list(items), commits=[], channel=ChannelSnapshot(channel_id="c", messages=[]), sprints=list(sprints), roster=[ANN], risks=list(risks), timezone="Asia/Colombo")


def delivered(facts):
    return [d.item_id for p in facts.people for d in p.delivered]


# ---- Delivered has a time limit


def test_an_item_done_before_the_sprint_started_is_not_delivered_but_one_done_on_or_after_its_first_day_is():
    facts = compute_morning_brief_facts(snapshot([item("A-1", "done", done_at="2026-10-23"), item("A-2", "done", done_at="2026-10-26"), item("A-3", "done", done_at="2026-10-27")]))
    assert facts.delivered_since == "2026-10-26" and delivered(facts) == ["A-2", "A-3"]


def test_with_no_current_sprint_delivered_means_the_last_seven_days():
    assert DELIVERED_DAYS_WITHOUT_A_SPRINT == 7
    facts = compute_morning_brief_facts(snapshot([item("A-1", "done", done_at="2026-10-19"), item("A-2", "done", done_at="2026-10-20")], sprints=()))
    assert facts.delivered_since == "2026-10-20" and delivered(facts) == ["A-2"]


def test_a_tracker_that_does_not_say_when_things_became_done_is_not_limited_and_keeps_the_plain_label():
    facts = compute_morning_brief_facts(snapshot([item("PM-1", "done"), item("PM-2", "done")]))
    assert facts.delivered_since is None and delivered(facts) == ["PM-1", "PM-2"]
    assert "- Delivered:" in generate_morning_brief(facts, ScriptedGateway()).content


def test_an_item_whose_done_date_is_unknown_is_kept_when_others_have_one():
    facts = compute_morning_brief_facts(snapshot([item("A-1", "done", done_at="2026-10-01"), item("A-2", "done")]))
    assert delivered(facts) == ["A-2"]  # nothing is hidden on a guess; the dated old one is out, the undated one stays


def test_only_done_items_are_delivered_and_open_ones_are_untouched_by_the_window():
    facts = compute_morning_brief_facts(snapshot([item("A-1", "in_progress"), item("A-2", "blocked"), item("A-3", "done", done_at="2026-10-26")]))
    person = facts.people[0]
    assert [d.item_id for d in person.pending] == ["A-1"] and [d.item_id for d in person.blocked] == ["A-2"] and [d.item_id for d in person.delivered] == ["A-3"]


def test_the_brief_says_since_when_it_is_counting_deliveries():
    content = generate_morning_brief(compute_morning_brief_facts(snapshot([item("A-1", "done", done_at="2026-10-26")])), ScriptedGateway()).content
    assert "- Delivered since 2026-10-26: " in content and "A-1" in content


def test_the_window_does_not_depend_on_which_day_of_the_sprint_it_is():
    late = ProjectSnapshot(**{**snapshot([item("A-1", "done", done_at="2026-10-26")]).model_dump(), "taken_at": "2026-10-29T03:00:00+00:00"})
    assert compute_morning_brief_facts(late).delivered_since == "2026-10-26"


# ---- unowned blocked items are said under Blockers


def blockers_section(facts):
    content = generate_morning_brief(facts, ScriptedGateway()).content
    return content.split("## Blockers\n", 1)[1].strip().splitlines()


def test_a_blocked_item_nobody_owns_is_listed_under_blockers_and_not_as_none():
    facts = compute_morning_brief_facts(snapshot([item("RSA-91", "blocked", owner=None, title="External driver is scanned at the weighbridge")]))
    assert blockers_section(facts) == ["- RSA-91 (External driver is scanned at the weighbridge): blocked in the tracker, and nobody is assigned."]


def test_an_unowned_item_that_is_not_blocked_is_not_a_blocker():
    assert blockers_section(compute_morning_brief_facts(snapshot([item("A-1", "in_progress", owner=None), item("A-2", "backlog", owner=None)]))) == ["- none."]


def test_a_blocked_item_with_an_owner_is_under_its_owner_and_not_repeated_under_blockers():
    assert blockers_section(compute_morning_brief_facts(snapshot([item("A-1", "blocked", owner="ann")]))) == ["- none."]


def test_an_unowned_blocked_item_a_risk_entry_already_names_is_not_said_twice():
    risk = Risk(id="RISK-1", title="The weighbridge scan is blocked", description="d", severity="high", status="open", related_item_id="RSA-91", opened_at="2026-10-20")
    section = blockers_section(compute_morning_brief_facts(snapshot([item("RSA-91", "blocked", owner=None)], risks=[risk])))
    assert any("RISK-1" in line or "weighbridge" in line for line in section) and not any("blocked in the tracker, and nobody is assigned" in line for line in section)


def test_several_unowned_blocked_items_are_each_listed_once_in_order():
    facts = compute_morning_brief_facts(snapshot([item("RSA-97", "blocked", owner=None), item("RSA-91", "blocked", owner=None)]))
    assert [line.split(" (")[0] for line in blockers_section(facts)] == ["- RSA-91", "- RSA-97"]


def test_an_unowned_blocked_item_is_still_in_the_breakdown_of_items_nobody_owns():
    content = generate_morning_brief(compute_morning_brief_facts(snapshot([item("RSA-91", "blocked", owner=None)])), ScriptedGateway()).content
    assert content.count("- RSA-91 (") == 2  # one list line under Nobody is assigned, one under Blockers
