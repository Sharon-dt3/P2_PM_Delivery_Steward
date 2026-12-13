"""The tracker's part of a morning brief or an end-of-day summary as text, in the same style as the chat brief beside it (pm.channelbrief.render): sections with a count, one
bullet per ticket, and "none recorded" where there is nothing, so a section never just vanishes.

No model words it. Written by code, every line is exactly what the tracker holds, and the same facts always make the same message.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pm.reporting.end_of_day_facts import (
    NEWLY_BLOCKED,
    OTHER_CHANGES,
    SHIPPED,
    STILL_PENDING,
    EndOfDayFacts,
    EodItem,
)
from pm.reporting.facts import MorningBriefFacts, SprintScopeFacts
from pm.state.diff import ADDED, FLAPPED, REASSIGNED, REMOVED
from pm.state.snapshot import UNMAPPED

LINES_PER_SECTION = 30  # a longer section is cut and says how many more there are, so a busy sprint does not make a message nobody reads
NOBODY = "nobody assigned"
_STATUS_WORDS = {"in_progress": "in progress", "in_review": "in review"}
_OWN_NAMES = re.compile(r" \((?:backlog|in_progress|in_review|blocked|done|UNMAPPED) to (?:backlog|in_progress|in_review|blocked|done|UNMAPPED)\)$")


@dataclass(frozen=True)
class Ticket:
    ref: str
    title: str
    note: str = ""  # who holds it, or its state when nobody does

    def line(self) -> str:
        return f"- {self.ref}: {' '.join(self.title.split())}" + (f" ({self.note})" if self.note else "")


def _held(facts: MorningBriefFacts, bucket: str) -> list[Ticket]:
    """The tickets of one bucket across everyone, a person's own together, each naming who holds it."""
    return [Ticket(i.item_id, i.title, person.name) for person in facts.people for i in getattr(person, bucket)]


def sections(facts: MorningBriefFacts, *, delivered_by_nobody: tuple[tuple[str, str], ...] = ()) -> list[tuple[str, str, list[Ticket]]]:
    """(key, heading, tickets) in reading order. Each ticket is in one section only; a blocked one that nobody holds is under Blocked, where it is seen.
    `delivered_by_nobody` is (id, title) of finished items with no assignee, which belong to no person's facts but are part of what got done."""
    blocked = _held(facts, "blocked") + [Ticket(u.item_id, u.title, NOBODY) for u in facts.unassigned if u.status == "blocked"]
    delivered = _held(facts, "delivered") + [Ticket(ref, title, NOBODY) for ref, title in delivered_by_nobody]
    unowned = [
        Ticket(u.item_id, u.title, f"the tracker says {u.raw_status!r}" if u.status == UNMAPPED else _STATUS_WORDS.get(u.status, u.status))
        for u in facts.unassigned if u.status != "blocked"
    ]
    unmapped = [Ticket(u.item_id, u.title, f"{person.name}; the tracker says {u.raw_status!r}") for person in facts.people for u in person.unmapped]
    risks = [Ticket(b.risk_id, b.title, f"{b.severity}, {b.related_item_id}" if b.related_item_id else b.severity) for b in facts.blockers]
    found = [
        ("blocked", "Blocked", blocked),
        ("delivered", f"Delivered since {facts.delivered_since}" if facts.delivered_since else "Delivered", delivered),
        ("pending", "Pending", _held(facts, "pending")),
        ("unassigned", "Nobody owns these", unowned),
        ("risk", "Open risks", risks),
    ]
    return found + ([("unmapped", "Status not recognised", unmapped)] if unmapped else [])


def _sprint_line(sprint: SprintScopeFacts | None) -> str:
    if sprint is None:
        return "No sprint on file covers this date."
    line = f"{sprint.display_name}: day {sprint.day_number} of {sprint.total_days}, {sprint.done_items} of {sprint.total_items} items done."
    return line + (" Other sprints are also running; their tickets are listed too." if sprint.others_current else "")


def _source_line(tracker_name: str) -> str:
    return f"Every line below is read from {tracker_name} or computed from it; none of it is generated."


def _blocks(found: list[tuple[str, str, list[Ticket]]]) -> list[str]:
    out: list[str] = []
    for _key, heading, tickets in found:
        out += ["", f"## {heading} ({len(tickets)})"]
        if not tickets:
            out.append("- none recorded")
            continue
        out += [ticket.line() for ticket in tickets[:LINES_PER_SECTION]]
        if len(tickets) > LINES_PER_SECTION:
            out.append(f"- and {len(tickets) - LINES_PER_SECTION} more")
    return out


def render_tracker_facts(facts: MorningBriefFacts, tracker_name: str, *, delivered_by_nobody: tuple[tuple[str, str], ...] = ()) -> str:
    return "\n".join([_sprint_line(facts.sprint), _source_line(tracker_name), *_blocks(sections(facts, delivered_by_nobody=delivered_by_nobody))])


def _what_happened(item: EodItem) -> str:
    """The change in a few words, with who holds the ticket."""
    if item.kind == ADDED:
        change = f"new today, now {_STATUS_WORDS.get(item.after_status, item.after_status)}"
    elif item.kind == REMOVED:
        change = "no longer in the tracker"
    elif item.kind == FLAPPED:
        change = f"moved and came back to {_STATUS_WORDS.get(item.after_status, item.after_status)}"
    elif item.kind == REASSIGNED:
        change = "handed over"
    else:
        # the tracker's own status names are what a reader knows; the move's trailing "(in_progress to done)" repeats them in P2's words
        change = _OWN_NAMES.sub("", item.move) if item.move else f"now {_STATUS_WORDS.get(item.after_status, item.after_status)}"
    return f"{change}; {item.assignee_name or NOBODY}"


def change_sections(facts: EndOfDayFacts) -> list[tuple[str, str, list[Ticket]]]:
    headings = ((SHIPPED, "Shipped"), (NEWLY_BLOCKED, "Newly blocked"), (STILL_PENDING, "Moved, still open"), (OTHER_CHANGES, "Other changes"))
    return [(key, heading, [Ticket(i.item_id, i.title, _what_happened(i)) for i in facts.sections[key]]) for key, heading in headings]


def render_tracker_changes(facts: EndOfDayFacts, sprint: SprintScopeFacts | None, tracker_name: str, *, since: str, scope: str | None = None) -> str:
    """`scope` says what the changes cover when it is more than the one sprint."""
    unchanged = facts.unchanged_open_count
    out = [scope or _sprint_line(sprint), f"What changed since {since}. {_source_line(tracker_name)}", *_blocks(change_sections(facts))]
    out += ["", f"{unchanged} other open {'item' if unchanged == 1 else 'items'} in this work did not change."]
    return "\n".join(out)


def entry_lines(found: list[tuple[str, str, list[Ticket]]]) -> list[dict]:
    """What each line of the message rests on, kept with the proposal."""
    return [
        {"section": f"tracker:{key}", "reference_id": ticket.ref, "text": " ".join(ticket.title.split()), "quote": None}
        for key, _heading, tickets in found
        for ticket in tickets
    ]


def evidence_lines(facts: MorningBriefFacts, *, delivered_by_nobody: tuple[tuple[str, str], ...] = ()) -> list[dict]:
    return entry_lines(sections(facts, delivered_by_nobody=delivered_by_nobody))


def change_evidence_lines(facts: EndOfDayFacts) -> list[dict]:
    return entry_lines(change_sections(facts))
