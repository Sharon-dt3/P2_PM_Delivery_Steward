"""The morning brief's list of open items nobody owns: a few are one line each; more are broken down by status with every item listed."""

from __future__ import annotations

import re

from pm.adapters.item_links import link_items
from pm.reporting import morning_brief as brief
from pm.reporting.facts import UnassignedFact

BASE = "https://dt3.example.invalid"


def item(n, status="backlog", raw=""):
    return UnassignedFact(item_id=f"RSA-{n}", title=f"Title {n}", status=status, raw_status=raw or status)


def lines(items):
    return brief._unassigned_lines(items)


def ids_in(text_lines):
    return re.findall(r"RSA-\d+", "\n".join(text_lines))


def test_a_few_items_are_one_line_each_exactly_as_before():
    got = lines([item(1, "in_review"), item(2, "UNMAPPED", "Waiting on vendor")])
    assert got == ["- RSA-1 (Title 1): nobody is assigned; status in_review.", "- RSA-2 (Title 2): nobody is assigned; status UNMAPPED (the tracker says 'Waiting on vendor')."]


def test_the_limit_for_the_one_line_each_form_is_the_flat_maximum():
    assert brief.UNASSIGNED_FLAT_MAX == 5
    assert all(line.startswith("- RSA-") and "nobody is assigned" in line for line in lines([item(n) for n in range(1, 6)]))
    assert lines([item(n) for n in range(1, 7)])[0] == "6 open items have nobody assigned, by status:"


def test_more_than_that_is_broken_down_by_status_with_a_count_blocked_first_and_every_item_listed_once():
    items = [item(n, "backlog") for n in range(1, 21)] + [item(n, "in_progress") for n in range(21, 51)] + [item(51, "blocked"), item(52, "blocked")] + [item(n, "in_review") for n in range(53, 60)]
    got = lines(items)
    assert got[0] == "59 open items have nobody assigned, by status:"
    headers = [line for line in got if line.startswith("**")]
    assert headers == ["**Blocked (2)**", "**In progress (30)**", "**In review (7)**", "**Backlog (20)**"]
    assert sorted(ids_in(got)) == sorted(f"RSA-{n}" for n in range(1, 60))  # every item, each exactly once
    assert got[1:4] == ["**Blocked (2)**", "- RSA-51 (Title 51).", "- RSA-52 (Title 52)."]


def test_an_unmapped_status_keeps_its_raw_value_in_its_own_group_after_the_mapped_ones():
    items = [item(n) for n in range(1, 5)] + [item(5, "UNMAPPED", "Parked?"), item(6, "UNMAPPED", "Parked?"), item(7, "UNMAPPED", "Other")]
    headers = [line for line in lines(items) if line.startswith("**")]
    assert headers == ["**Backlog (4)**", "**UNMAPPED (the tracker says 'Other') (1)**", "**UNMAPPED (the tracker says 'Parked?') (2)**"]


def test_nothing_is_dropped_silently_a_very_long_list_is_cut_with_a_count_per_group():
    items = [item(n, "backlog") for n in range(1, 91)] + [item(n, "in_progress") for n in range(91, 141)]
    got = lines(items)
    listed = ids_in([line for line in got if line.startswith("- RSA-")])
    assert len(listed) == brief.UNASSIGNED_LINES_MAX
    notes = [line for line in got if line.startswith("- and ")]
    assert notes == ["- and 40 more are not listed here, to keep this message short."]  # in progress comes first and is whole; 40 backlog items are the rest
    assert 140 - len(listed) == 40


def test_exactly_the_limit_is_listed_in_full_with_no_cut_note():
    got = lines([item(n) for n in range(1, brief.UNASSIGNED_LINES_MAX + 1)])
    assert len(ids_in(got)) == brief.UNASSIGNED_LINES_MAX and not any(line.startswith("- and ") for line in got)


def test_every_item_in_the_breakdown_becomes_a_link_when_the_tracker_has_pages():
    class Pages:
        def project_keys(self):
            return ("RSA",)

        def item_url(self, item_id):
            return f"{BASE}/browse/{item_id}"

    text = "\n".join(lines([item(n) for n in range(1, 9)]))
    linked = link_items(text, Pages())
    assert all(f"[RSA-{n}]({BASE}/browse/RSA-{n})" in linked for n in range(1, 9))
