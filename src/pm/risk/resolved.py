"""When a block that a risk-log entry was about is over. Pure Python over the tracker's own status history; no model, nothing written.

Two questions, both answered from the history alone, since the log keeps no date on which an entry was closed:

  find_resolved   which OPEN entries are about an item that has left `blocked` since the entry was opened and is not blocked now: a person can be
                  asked whether to close them (pm.risk.closing)
  reblocked       which items are blocked again after the block an entry was about had ended, where that entry is no longer open: such an entry
                  does not cover the new block, so gap detection may propose it afresh (pm.risk.promotion)

An entry about an item that never left `blocked` since it was opened is in neither: a risk written about something else is not asked about, and a
closed entry still covers the block it was closed during. Where the tracker cannot say (the item is gone, or its status is one P2 does not
recognise) nothing is concluded.
"""

from __future__ import annotations

from dataclasses import dataclass

from pm.adapters.risk_log import Risk
from pm.adapters.tracker import Tracker, TransitionRecord
from pm.risk.age import BLOCKED, local_date
from pm.state.moments import parse_moment
from pm.state.snapshot import UNMAPPED, NormalizedItem, ProjectSnapshot

OPEN = "open"


@dataclass(frozen=True)
class Resolved:
    """An open entry whose item is no longer blocked."""

    risk: Risk
    item: NormalizedItem
    left_at: str  # when the item last left blocked, as the tracker recorded it
    left_on: str  # the same, as a date in the project's timezone

    @property
    def status_now(self) -> str:
        return self.item.status_label or self.item.status.replace("_", " ")


def _left_blocked(transitions: list[TransitionRecord], *, snapshot: ProjectSnapshot, since: str) -> tuple[str, str] | None:
    """(timestamp, local date) of the latest move out of blocked on or after the date `since`, up to the snapshot's moment."""
    moment = parse_moment(snapshot.taken_at)
    for record in reversed(transitions):
        if record.from_status != BLOCKED or record.to_status == BLOCKED or parse_moment(record.changed_at) > moment:
            continue
        day = local_date(record.changed_at, snapshot.timezone).isoformat()
        return (record.changed_at, day) if day >= since else None
    return None


def find_resolved(snapshot: ProjectSnapshot, risks: list[Risk], tracker: Tracker) -> list[Resolved]:
    """`risks`: the log's own entries. Sorted by risk id."""
    items = {item.id: item for item in snapshot.items}
    found = []
    for risk in sorted((r for r in risks if r.status == OPEN), key=lambda r: r.id):
        item = items.get(risk.related_item_id or "")
        if item is None or item.status in (BLOCKED, UNMAPPED):
            continue
        left = _left_blocked(tracker.list_transitions(item.id), snapshot=snapshot, since=risk.opened_at)
        if left:
            found.append(Resolved(risk, item, *left))
    return found


def reblocked(snapshot: ProjectSnapshot, tracker: Tracker) -> dict[str, tuple[str, ...]]:
    """Item id -> the ids of the entries that were about an earlier block of it, for items blocked now."""
    blocked = {item.id for item in snapshot.items if item.status == BLOCKED}
    found: dict[str, list[str]] = {}
    for risk in snapshot.risks:
        item_id = risk.related_item_id
        if risk.status == OPEN or item_id not in blocked:
            continue
        if _left_blocked(tracker.list_transitions(item_id), snapshot=snapshot, since=risk.opened_at):
            found.setdefault(item_id, []).append(risk.id)
    return {item_id: tuple(sorted(ids)) for item_id, ids in found.items()}
