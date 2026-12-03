"""The tracker's part of a morning brief as text: one ticket per line under the person who holds it, written by code from the facts.

No model words it. A ticket's key and title say what it is, and a sentence around each only repeats the person's name; written by code, every line is
exactly what the tracker holds, and the same facts always make the same message.
"""

from __future__ import annotations

from pm.reporting.facts import MorningBriefFacts, PersonFacts
from pm.state.snapshot import UNMAPPED

LINES_PER_LIST = 30  # a longer list is cut and says how many more there are, so one busy person does not make a message nobody reads
_STATUS_WORDS = {"in_progress": "in progress", "in_review": "in review"}


def _one_line(title: str) -> str:
    return " ".join(title.split())


def _ticket(item_id: str, title: str, note: str = "") -> str:
    return f"- {item_id}: {_one_line(title)}" + (f" ({note})" if note else "")


def _list(heading: str, lines: list[str]) -> list[str]:
    more = [f"- and {len(lines) - LINES_PER_LIST} more"] if len(lines) > LINES_PER_LIST else []
    return ["", f"**{heading} ({len(lines)})**", *lines[:LINES_PER_LIST], *more]


def _status(status: str, raw_status: str | None) -> str:
    return f"the tracker says {raw_status!r}" if status == UNMAPPED else _STATUS_WORDS.get(status, status)


def _person_groups(person: PersonFacts, delivered_since: str | None) -> list[tuple[str, str, list[str]]]:
    """(short name, heading, ticket lines) in the order a reader needs them: what is stuck, what got done, what is left."""
    delivered = f"Delivered since {delivered_since}" if delivered_since else "Delivered"
    return [
        ("Blocked", "Blocked", [_ticket(i.item_id, i.title) for i in person.blocked]),
        ("Delivered", delivered, [_ticket(i.item_id, i.title) for i in person.delivered]),
        ("Pending", "Pending", [_ticket(i.item_id, i.title) for i in person.pending]),
    ]


def _person(person: PersonFacts, delivered_since: str | None) -> list[str]:
    out = ["", f"## {person.name}"]
    empty = []
    for short, heading, lines in _person_groups(person, delivered_since):
        if lines:
            out += _list(heading, lines)
        else:
            empty.append(f"{short}: none")
    if person.unmapped:
        out += _list("Status not recognised", [_ticket(u.item_id, u.title, _status(UNMAPPED, u.raw_status)) for u in person.unmapped])
    if empty:
        out += ["", ". ".join(empty) + "."]
    return out


def _sprint_line(facts: MorningBriefFacts) -> str:
    sprint = facts.sprint
    if sprint is None:
        return "No sprint on file covers this date."
    line = f"{sprint.display_name}: day {sprint.day_number} of {sprint.total_days}, {sprint.done_items} of {sprint.total_items} items done."
    return line + (" Other sprints are also running; their tickets are listed too." if sprint.others_current else "")


def render_tracker_facts(facts: MorningBriefFacts) -> str:
    out = [_sprint_line(facts)]
    for person in facts.people:
        out += _person(person, facts.delivered_since)
    if facts.unassigned:
        out += ["", "## Nobody is assigned"]
        out += _list("Open", [_ticket(u.item_id, u.title, _status(u.status, u.raw_status)) for u in facts.unassigned])
    out += ["", f"## Open risks on these tickets ({len(facts.blockers)})"]
    out += [f"- {b.risk_id} [{b.severity}]: {_one_line(b.title)}" + (f" ({b.related_item_id})" if b.related_item_id else "") for b in facts.blockers]
    if not facts.blockers:
        out.append("- none")
    return "\n".join(out)


def evidence_lines(facts: MorningBriefFacts) -> list[dict]:
    """What each line of the message rests on, kept with the proposal."""
    found: list[tuple[str, str, str]] = []
    for person in facts.people:
        for section, items in (("blocked", person.blocked), ("delivered", person.delivered), ("pending", person.pending), ("unmapped", person.unmapped)):
            found += [(section, i.item_id, i.title) for i in items]
    found += [("unassigned", u.item_id, u.title) for u in facts.unassigned]
    found += [("risk", b.risk_id, b.title) for b in facts.blockers]
    return [{"section": f"tracker:{section}", "reference_id": reference, "text": _one_line(text), "quote": None} for section, reference, text in found]
