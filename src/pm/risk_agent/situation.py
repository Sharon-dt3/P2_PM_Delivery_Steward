"""What the agent is shown about one open risk: the entry, the item it is about, what has happened to it, and who can be asked.

Everything is read from this agent's own tracker and risk log. Each thing it is shown is a numbered fact with an id, so that a
judgement can cite the fact it rests on, and people appear as ids only, never names, so a name cannot end up in a model call or in a
draft (the draft carries {person} where a name goes).
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from datetime import datetime, timezone

from pm.adapters.risk_log import Risk
from pm.adapters.tracker import Tracker
from pm.state.moments import parse_moment

RECENT_COMMENTS = 8
RECENT_MOVES = 8
TEXT_LIMIT = 600
ASSIGNEE, LEAD = "the item's assignee", "the lead"


def plain_text(text: str) -> str:
    """What a reader sees: tags removed, entities decoded, spaces collapsed."""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", text or ""))).strip()


@dataclass(frozen=True)
class Fact:
    id: str
    kind: str
    at: datetime | None
    text: str


@dataclass(frozen=True)
class Situation:
    risk: Risk
    facts: tuple[Fact, ...]
    people: dict[str, str]
    """person_id -> role: the item's assignee and the lead, the only people it can name."""
    quiet_hours: float | None
    """Hours since the last thing happened to the item (a move or a comment); None when it has no item or no history."""
    age_days: float

    def said(self) -> dict[str, Fact]:
        return {fact.id: fact for fact in self.facts}


def _moment(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return parse_moment(value).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def open_risks(risks: list[Risk]) -> list[Risk]:
    return [risk for risk in risks if risk.status == "open"]


def situation_for(risk: Risk, tracker: Tracker, lead_id: str | None, now: datetime) -> Situation:
    """The situation for one risk. A tracker that cannot be read raises: the risk is then left for the next pass."""
    facts = [Fact(f"risk:{risk.id}", "risk", _moment(risk.opened_at), _risk_text(risk))]
    people: dict[str, str] = {}
    last: datetime | None = None
    if risk.related_item_id:
        item = tracker.get_item(risk.related_item_id)
        shown = item.status_label or item.status
        facts.append(Fact(f"item:{item.id}", "item", None, f"Item {item.id} is {shown}; assigned: {'yes' if item.assignee_id else 'no one'}."))
        if item.assignee_id:
            people[item.assignee_id] = ASSIGNEE
        moves = tracker.list_transitions(item.id)[-RECENT_MOVES:]
        for number, move in enumerate(moves, 1):
            at = _moment(move.changed_at)
            facts.append(Fact(f"move:{item.id}:{number}", "move", at, f"Moved from {move.from_status} to {move.to_status} on {move.changed_at}."))
            last = max(filter(None, (last, at)), default=None)
        for comment in tracker.list_comments(item.id)[-RECENT_COMMENTS:]:
            at = _moment(comment.created_at)
            who = comment.author_id or "someone"
            facts.append(Fact(f"comment:{item.id}:{comment.id}", "comment", at, f"Comment by {who} on {comment.created_at}: {plain_text(comment.body)[:TEXT_LIMIT]}"))
            last = max(filter(None, (last, at)), default=None)
    if lead_id:
        people.setdefault(lead_id, LEAD)
    opened = _moment(risk.opened_at)
    return Situation(
        risk, tuple(facts), people,
        None if last is None else round((now - last).total_seconds() / 3600, 1),
        0.0 if opened is None else round((now - opened).total_seconds() / 86400, 1),
    )


def _risk_text(risk: Risk) -> str:
    return f"Risk {risk.id} ({risk.severity}, {risk.status}), opened {risk.opened_at}: {plain_text(risk.title)}. {plain_text(risk.description)[:TEXT_LIMIT]}"
