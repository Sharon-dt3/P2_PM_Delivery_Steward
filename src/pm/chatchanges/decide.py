"""Which of the tracker's statuses the person meant. No model and no tracker here."""

from __future__ import annotations

import re
from dataclasses import dataclass

from pm.adapters.tracker import StatusMove

MOVE, ALREADY, ASK, UNAVAILABLE = "move", "already", "ask", "unavailable"


@dataclass(frozen=True)
class Choice:
    kind: str
    target: str | None = None  # the status to move to, for a move; the status it has, for already
    options: tuple[str, ...] = ()


def _says(words: str, name: str) -> bool:
    """Whether the words name this status: "in progress" for In Progress, and "resolve" or "close" for Resolved or Closed."""
    forms = [name.lower()] + ([name.lower()[:-1]] if name.lower().endswith("d") else [])
    return any(re.search(rf"(?<!\w){re.escape(form)}(?!\w)", words.lower()) for form in forms)


def choose(words: str, group: str | None, current: StatusMove, moves: list[StatusMove]) -> Choice:
    others = [m for m in moves if m.name.lower() != current.name.lower()]
    named = [m for m in others if _says(words, m.name)]
    if named:
        return Choice(MOVE, max(named, key=lambda m: len(m.name)).name)
    if words and _says(words, current.name):
        return Choice(ALREADY, current.name)
    if group is None:
        return Choice(ASK, options=tuple(m.name for m in others))
    if current.group == group:
        return Choice(ALREADY, current.name)
    same = [m.name for m in others if m.group == group]
    if len(same) == 1:
        return Choice(MOVE, same[0])
    if same:
        return Choice(ASK, options=tuple(same))
    return Choice(UNAVAILABLE, options=tuple(m.name for m in others))
