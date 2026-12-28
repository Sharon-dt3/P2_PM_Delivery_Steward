"""Across several projects the morning brief is written project by project, and a project with no sprint running is not left out."""

from __future__ import annotations

from datetime import date, datetime, timezone

import pytest

from pm.adapters.tracker import TrackerItem
from pm.channelbrief.by_project import in_view, render_by_project, spans_projects
from pm.channelbrief.tracker_section import NoTrackerBrief, in_hand
from pm.state.snapshot import build_current_snapshot

MOMENT = datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc)
DAY = date(2026, 9, 16)
TZ = "Asia/Colombo"


def item(item_id, status, *, sprint="none", done_at=None, title=None):
    return TrackerItem(id=item_id, title=title or f"Title of {item_id}", status=status, sprint_id=sprint, created_at="2026-08-01", done_at=done_at)


@pytest.fixture()
def several(seeded_db_path):
    """The seeded project, with a sprint running, plus one with none: blocked and under way work in it, and one with only a backlog."""
    whole = build_current_snapshot(seeded_db_path, taken_at=MOMENT.isoformat(), tz_name=TZ)
    extra = [item("RSA-1", "blocked"), *[item(f"RSA-{n}", "in_progress") for n in range(2, 9)], item("RSA-9", "done", done_at="2026-09-14"),
             item("RSA-10", "done", done_at="2026-07-01"), item("RSA-11", "backlog"), item("CNG-1", "backlog"), item("CNG-2", "backlog")]
    return whole.model_copy(update={"items": [*whole.items, *extra]})


def test_one_project_is_one_project_and_two_are_several():
    assert not spans_projects([item("A-1", "done"), item("A-2", "done")])
    assert spans_projects([item("A-1", "done"), item("B-1", "done")])


def test_in_view_is_a_running_sprint_or_blocked_or_under_way_or_just_finished():
    seen = [i.id for i in (item("A-1", "backlog", sprint="s"), item("A-2", "blocked"), item("A-3", "in_review"), item("A-4", "done", done_at="2026-09-10"),
                           item("A-5", "done", done_at="2026-09-01"), item("A-6", "backlog"), item("A-7", "done")) if in_view(i, DAY, {"s"})]

    assert seen == ["A-1", "A-2", "A-3", "A-4"]


def test_work_in_a_project_with_no_sprint_running_is_in_hand(several):
    held = {i.id for i in in_hand(several, frozenset()).items}

    assert {"RSA-1", "RSA-2", "RSA-9"} <= held
    assert not held & {"RSA-10", "RSA-11", "CNG-1", "CNG-2"}


def test_within_one_project_no_running_sprint_still_means_nothing_to_report(several):
    with pytest.raises(NoTrackerBrief, match="no sprint is running on 2026-09-16 in CNG"):
        in_hand(several, frozenset({"CNG"}))


def test_every_project_with_open_work_is_named_with_its_counts_and_what_is_listed(several):
    text, found = render_by_project(several, DAY, [], "Jira")

    assert text.startswith("3 projects have open work; 2 have something under way, blocked, in a sprint or just finished.")
    assert "## RSA: no sprint running; 1 blocked, 7 in progress or in review, 1 done in 7 days" in text
    block = text.split("## RSA")[1].split("\n## ")[0]
    assert [line.split(":")[0] for line in block.splitlines() if line.startswith("- ")] == ["- RSA-1", "- RSA-2", "- RSA-3", "- RSA-4", "- RSA-9", "- and 4 more"]
    assert "## PM: " in text and "- CNG (2 open)" in text
    assert {t.ref for _, _, tickets in found for t in tickets} >= {"RSA-1", "RSA-9"}


def test_the_project_with_something_blocked_comes_first(several):
    only = several.model_copy(update={"items": [item("AAA-1", "in_progress"), item("ZZZ-1", "blocked")], "sprints": []})

    text, _ = render_by_project(only, DAY, [], "Jira")

    assert text.index("## ZZZ") < text.index("## AAA")
