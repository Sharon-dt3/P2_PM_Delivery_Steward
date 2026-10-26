"""One rule for "the current sprint", used by the brief, the weekly report and the weekly report's own check, so they can never pick different ones."""

from __future__ import annotations

from datetime import date

from pm.adapters.tracker import Assignee, Sprint
from pm.eval.pm12_cases import ScriptedGateway
from pm.reporting.facts import compute_morning_brief_facts
from pm.reporting.morning_brief import generate_morning_brief
from pm.reporting.weekly import compute_weekly_facts, render_weekly_report
from pm.reporting.weekly_check import check_report
from pm.state.current_sprint import choose_current_sprint
from pm.state.snapshot import ChannelSnapshot, NormalizedItem, ProjectSnapshot

TODAY = "2026-10-27T03:00:00+00:00"  # Tuesday 27 Oct, 08:30 in Colombo
DAY = date(2026, 10, 27)


def sprint(sid, start="2026-10-26", end="2026-10-30"):
    return Sprint(id=sid, display_name=f"Sprint {sid}", start_date=start, end_date=end)


def item(n, sprint_id, status="backlog"):
    return NormalizedItem(id=f"XX-{n}", title=f"Title {n}", status=status, raw_status=status, sprint_id=sprint_id, created_at="2026-10-01")


def snapshot(sprints, items, taken_at=TODAY):
    return ProjectSnapshot(taken_at=taken_at, items=items, commits=[], channel=ChannelSnapshot(channel_id="c", messages=[]), sprints=sprints, roster=[Assignee(id="a", display_name="A")], timezone="Asia/Colombo")


def test_with_one_sprint_running_it_is_chosen_and_nothing_else_is_said():
    assert choose_current_sprint(snapshot([sprint("1"), sprint("2", "2026-11-02", "2026-11-06")], [item(1, "1")]), DAY) == (sprint("1"), False)


def test_with_no_sprint_covering_the_day_there_is_none():
    assert choose_current_sprint(snapshot([sprint("1", "2026-10-01", "2026-10-05")], [item(1, "1")]), DAY) == (None, False)


def test_the_first_and_last_day_of_a_sprint_are_inside_it():
    assert choose_current_sprint(snapshot([sprint("1")], []), date(2026, 10, 26))[0] is not None
    assert choose_current_sprint(snapshot([sprint("1")], []), date(2026, 10, 30))[0] is not None
    assert choose_current_sprint(snapshot([sprint("1")], []), date(2026, 10, 31))[0] is None


def test_with_several_running_the_one_with_the_most_items_is_chosen_and_the_others_are_noted():
    chosen, others = choose_current_sprint(snapshot([sprint("1"), sprint("2"), sprint("3")], [item(1, "1"), item(2, "2"), item(3, "2"), item(4, "2"), item(5, "3"), item(6, "3")]), DAY)
    assert chosen.id == "2" and others is True


def test_a_tie_goes_to_the_sprint_that_started_first_then_to_the_lower_id():
    items = [item(1, "5"), item(2, "6")]
    assert choose_current_sprint(snapshot([sprint("6", "2026-10-26"), sprint("5", "2026-10-27")], items), DAY)[0].id == "6"
    assert choose_current_sprint(snapshot([sprint("9"), sprint("4")], [item(1, "9"), item(2, "4")]), DAY)[0].id == "4"


def test_the_answer_does_not_depend_on_the_order_the_sprints_are_listed_in():
    items = [item(1, "a"), item(2, "a"), item(3, "b")]
    forward = choose_current_sprint(snapshot([sprint("a"), sprint("b")], items), DAY)
    backward = choose_current_sprint(snapshot([sprint("b"), sprint("a")], items), DAY)
    assert forward == backward


def overlapping():
    items = [item(1, "1"), item(2, "2"), item(3, "2", "done"), item(4, "2")]
    return snapshot([sprint("1"), sprint("2")], items)


def test_the_brief_the_weekly_report_and_its_check_all_pick_the_same_sprint_when_two_are_running():
    end = overlapping()
    start = snapshot(end.sprints, [item(1, "1")], "2026-10-20T03:00:00+00:00")
    previous = snapshot(end.sprints, [item(1, "1")], "2026-10-13T03:00:00+00:00")
    brief_facts = compute_morning_brief_facts(end)
    weekly = compute_weekly_facts(end, start, previous)
    assert brief_facts.sprint.sprint_id == weekly.sprint.sprint_id == "2"
    assert check_report(weekly, render_weekly_report(weekly, None), end, start, previous) == []  # it used to disagree with its own check and be refused


def test_the_brief_and_the_weekly_report_say_that_other_sprints_are_also_running_without_a_number():
    end = overlapping()
    start = snapshot(end.sprints, [item(1, "1")], "2026-10-20T03:00:00+00:00")
    previous = snapshot(end.sprints, [item(1, "1")], "2026-10-13T03:00:00+00:00")
    brief = generate_morning_brief(compute_morning_brief_facts(end), ScriptedGateway()).content
    weekly = render_weekly_report(compute_weekly_facts(end, start, previous), None)
    assert "More than one sprint is under way across these projects; this is the one with the most items." in brief
    assert "More than one sprint is under way across these projects; this report covers the one with the most items." in weekly


def test_with_one_sprint_nothing_is_added_to_the_brief_or_the_weekly_report():
    end = snapshot([sprint("1")], [item(1, "1"), item(2, "1", "done")])
    start = snapshot([sprint("1")], [item(1, "1")], "2026-10-20T03:00:00+00:00")
    previous = snapshot([sprint("1")], [item(1, "1")], "2026-10-13T03:00:00+00:00")
    assert "More than one sprint" not in generate_morning_brief(compute_morning_brief_facts(end), ScriptedGateway()).content
    assert "More than one sprint" not in render_weekly_report(compute_weekly_facts(end, start, previous), None)


def test_the_check_agrees_with_the_report_whatever_order_the_sprints_are_listed_in():
    """The check once took the LAST running sprint and the report the first; with the chosen sprint listed first the two used to disagree."""
    end = snapshot([sprint("2"), sprint("1")], overlapping().items)  # the sprint with the most items is first, another is last
    start = snapshot(end.sprints, [item(1, "1")], "2026-10-20T03:00:00+00:00")
    previous = snapshot(end.sprints, [item(1, "1")], "2026-10-13T03:00:00+00:00")
    weekly = compute_weekly_facts(end, start, previous)
    assert weekly.sprint.sprint_id == "2"
    assert check_report(weekly, render_weekly_report(weekly, None), end, start, previous) == []
