"""A move is worded with the tracker's own status names (Jira: "In Discovery to Drafted"), and identical moves are reported as one line."""

from __future__ import annotations

import pytest

from pm.adapters.tracker import TrackerMock, TransitionRecord
from pm.reporting.end_of_day_facts import (
    OTHER_CHANGES,
    SECTION_ORDER,
    SHIPPED,
    STILL_PENDING,
    EndOfDayFacts,
    EodItem,
)
from pm.reporting.end_of_day_summary import GROUP_MIN, generate_end_of_day_summary
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.state.diff import STATUS_CHANGED, compute_delta
from pm.state.snapshot import ChannelSnapshot, NormalizedItem, ProjectSnapshot

MORNING = "2026-10-26T02:30:00+00:00"
EVENING = "2026-10-26T12:00:00+00:00"
DURING = "2026-10-26T06:00:00+00:00"


class HistoryTracker(TrackerMock):
    """Only list_transitions is asked of the tracker by the diff; the rest is never used here."""

    def __init__(self, history):
        self._history = history

    def list_transitions(self, item_id):
        return self._history.get(item_id, [])


def snapshot(taken_at, **items):
    return ProjectSnapshot(
        taken_at=taken_at,
        items=[NormalizedItem(id=i, title=i, status=s, raw_status=s, sprint_id="1", created_at="2026-10-01", status_label=label) for i, (s, label) in items.items()],
        commits=[],
        channel=ChannelSnapshot(channel_id="c", messages=[]),
    )


def move(item, before, after, before_label=None, after_label=None, at=DURING):
    return TransitionRecord(item_id=item, from_status=before, to_status=after, changed_at=at, from_label=before_label, to_label=after_label)


def delta_for(item, before_pair, after_pair, transitions):
    before = snapshot(MORNING, **{item: before_pair})
    after = snapshot(EVENING, **{item: after_pair})
    return compute_delta(before, after, HistoryTracker({item: transitions})).items


# ---- the move is worded with the tracker's own names


def test_a_move_names_the_trackers_own_statuses_and_then_p2s_words():
    (entry,) = delta_for("RDR-1", ("in_progress", "In Discovery"), ("backlog", "Drafted"), [move("RDR-1", "in_progress", "backlog", "In Discovery", "Drafted")])
    assert entry.description == "RDR-1 moved from In Discovery to Drafted (in_progress to backlog)."
    assert (entry.before_label, entry.after_label, entry.move) == ("In Discovery", "Drafted", "from In Discovery to Drafted (in_progress to backlog)")


def test_a_tracker_that_gives_no_names_is_worded_exactly_as_before():
    (entry,) = delta_for("PM-1", ("in_progress", None), ("done", None), [move("PM-1", "in_progress", "done")])
    assert entry.description == "PM-1 moved from in_progress to done." and entry.before_label is None and entry.move == "from in_progress to done"


def test_two_unmapped_statuses_are_named_once_without_a_pointless_unmapped_to_unmapped():
    (entry,) = delta_for("RDR-2", ("UNMAPPED", "Alpha"), ("UNMAPPED", "Beta"), [move("RDR-2", "Alpha", "Beta", "Alpha", "Beta")])
    assert entry.description == "RDR-2 moved from Alpha to Beta." and "UNMAPPED to UNMAPPED" not in entry.description


def test_a_move_from_a_mapped_to_an_unmapped_status_says_so_in_p2s_words():
    (entry,) = delta_for("RDR-3", ("in_progress", "In Discovery"), ("UNMAPPED", "Weird"), [move("RDR-3", "in_progress", "Weird", "In Discovery", "Weird")])
    assert entry.description == "RDR-3 moved from In Discovery to Weird (in_progress to UNMAPPED)."


def test_when_the_trackers_name_is_the_same_as_p2s_word_it_is_not_said_twice():
    (entry,) = delta_for("RDR-4", ("in_progress", "in_progress"), ("done", "done"), [move("RDR-4", "in_progress", "done", "in_progress", "done")])
    assert entry.description == "RDR-4 moved from in_progress to done."


def test_the_name_comes_from_the_history_when_the_item_moved_more_than_once():
    history = [move("RDR-5", "in_progress", "in_review", "In Discovery", "Testing", at="2026-10-26T04:00:00+00:00"), move("RDR-5", "in_review", "done", "Testing", "Done", at="2026-10-26T08:00:00+00:00")]
    (entry,) = delta_for("RDR-5", ("in_progress", "In Discovery"), ("done", "Done"), history)
    assert entry.before_label == "In Discovery" and entry.after_label == "Done"
    assert entry.description.startswith("RDR-5 moved from In Discovery to Done (in_progress to done) after 2 transitions")


def test_a_move_between_two_statuses_p2_maps_to_the_same_word_is_not_a_change_in_p2s_view():
    """Idea, In Analysis, Drafted, In Refinement and Ready are all backlog: moving between them changes nothing P2 reports."""
    assert delta_for("RDR-6", ("backlog", "Idea"), ("backlog", "Ready"), [move("RDR-6", "backlog", "backlog", "Idea", "Ready")]) == []


# ---- identical moves are one line


def eod_item(item_id, move_text="from In Discovery to Drafted (in_progress to backlog)", owner=None, kind=STATUS_CHANGED, transitions=1, section=OTHER_CHANGES):
    return EodItem(
        item_id=item_id, title=f"Title of {item_id}", assignee_id=owner, assignee_name=owner, kind=kind, before_status="in_progress", after_status="backlog",
        transitions_in_window=transitions, move=move_text, detail=f'{item_id} moved {move_text}. Title: "Title of {item_id}". Owner: {owner or "unassigned"}.', section=section,
    )


def facts_with(**by_section):
    sections = {key: by_section.get(key, []) for key in SECTION_ORDER}
    return EndOfDayFacts(
        local_date="2026-10-26", timezone="Asia/Colombo", morning_taken_at=MORNING, evening_taken_at=EVENING, sections=sections, unchanged_open_count=0,
    )


def lines_of(facts, key=OTHER_CHANGES):
    text = generate_end_of_day_summary(facts, ScriptedSummaryGateway()).content
    body = text.split(f"## {key_title(key)}\n", 1)[1].split("\n\n", 1)[0]
    return [line for line in body.splitlines() if line.startswith("- ")]


def key_title(key):
    from pm.reporting.end_of_day_summary import SECTION_TITLES

    return SECTION_TITLES[key]


def test_five_identical_moves_are_one_line_naming_every_item_once():
    facts = facts_with(**{OTHER_CHANGES: [eod_item(f"RDR-{n}") for n in range(128, 133)]})
    (line,) = lines_of(facts)
    assert line == "- 5 items moved from In Discovery to Drafted (in_progress to backlog): RDR-128, RDR-129, RDR-130, RDR-131, RDR-132. Owner: unassigned."


def test_grouping_starts_at_the_minimum_and_not_below_it():
    assert GROUP_MIN == 3
    assert len(lines_of(facts_with(**{OTHER_CHANGES: [eod_item(f"RDR-{n}") for n in range(1, GROUP_MIN + 1)]}))) == 1
    assert len(lines_of(facts_with(**{OTHER_CHANGES: [eod_item(f"RDR-{n}") for n in range(1, GROUP_MIN)]}))) == GROUP_MIN - 1


def test_different_owners_are_grouped_apart_and_a_small_group_keeps_its_own_lines():
    items = [eod_item("A-1", owner="Ann"), eod_item("A-2", owner="Ann"), eod_item("A-3", owner="Ann"), eod_item("B-1", owner="Bob"), eod_item("B-2", owner="Bob")]
    lines = lines_of(facts_with(**{OTHER_CHANGES: items}))
    assert lines[0] == "- 3 items moved from In Discovery to Drafted (in_progress to backlog): A-1, A-2, A-3. Owner: Ann."
    assert len(lines) == 3 and lines[1].startswith("- B-1 moved") and lines[2].startswith("- B-2 moved")


def test_different_moves_are_not_grouped_together():
    items = [eod_item(f"X-{n}", "from Idea to Drafted (backlog to backlog)") for n in (1, 2, 3)] + [eod_item(f"Y-{n}") for n in (1, 2, 3)]
    assert len(lines_of(facts_with(**{OTHER_CHANGES: items}))) == 2


def test_an_item_that_bounced_or_is_not_a_status_change_is_never_grouped():
    items = [eod_item(f"R-{n}", transitions=2) for n in (1, 2, 3)] + [eod_item(f"S-{n}", kind="added") for n in (1, 2, 3)]
    assert len(lines_of(facts_with(**{OTHER_CHANGES: items}))) == 6


def test_the_grouped_line_takes_the_place_of_its_first_member_and_other_lines_keep_their_order():
    items = [eod_item("A-1", "from Alpha to Beta"), eod_item("G-1"), eod_item("Z-1", "from Gamma to Delta"), eod_item("G-2"), eod_item("G-3")]
    lines = lines_of(facts_with(**{OTHER_CHANGES: items}))
    assert [line.split(" moved")[0] for line in lines] == ["- A-1", "- 3 items", "- Z-1"]


def test_grouping_is_within_a_section_and_other_sections_are_untouched():
    shipped = [eod_item(f"S-{n}", "from Testing to Done (in_review to done)", section=SHIPPED) for n in (1, 2, 3)]
    pending = [eod_item("P-1", section=STILL_PENDING), eod_item("P-2", section=STILL_PENDING)]
    facts = facts_with(**{SHIPPED: shipped, STILL_PENDING: pending})
    assert len(lines_of(facts, SHIPPED)) == 1 and len(lines_of(facts, STILL_PENDING)) == 2


def test_each_item_is_still_grounded_on_its_own_line_underneath_the_grouped_one():
    facts = facts_with(**{OTHER_CHANGES: [eod_item(f"RDR-{n}") for n in range(1, 6)]})
    summary = generate_end_of_day_summary(facts, ScriptedSummaryGateway())
    assert [line.message_id for line in summary.sections[OTHER_CHANGES]] == [f"item:RDR-{n}" for n in range(1, 6)]
    assert summary.content.count("RDR-3") == 1


@pytest.mark.parametrize("count", [3, 7])
def test_the_count_in_the_line_is_the_number_of_items(count):
    (line,) = lines_of(facts_with(**{OTHER_CHANGES: [eod_item(f"I-{n}") for n in range(1, count + 1)]}))
    assert line.startswith(f"- {count} items moved")
