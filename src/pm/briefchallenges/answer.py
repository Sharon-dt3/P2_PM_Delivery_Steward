"""What is said back to a challenge. The brief is made by code from the tracker and the risk log, so a challenge is checked
by making it again and comparing: no model decides whether the person is right."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date

from pm.briefchallenges.find import KEY, PostedBrief

CORRECTED, UNCHANGED = "corrected", "unchanged"
CHAT_HEADING = "**From the team chat**"  # what is under it is copied from the work summariser's record, and challenged there
_SHOWN = 8
_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_UNSAID = re.compile(r"^\*(?:Made by |Agent: ).*\*$")  # who made it and where: added when posting, and says nothing about the work
_NOT_READ = "Not available:"  # a brief made while the tracker could not be read says this; it corrects nothing
_MISSING = re.compile(r"\b(?:missing|left (?:\w+ )?out|my (?:update|work))\b", re.IGNORECASE)


@dataclass(frozen=True)
class Reply:
    outcome: str
    text: str


def _lines(content: str, key: str | None) -> list[str]:
    """The tracker's and risk log's lines of a brief, those about `key` when one is given."""
    named = re.compile(rf"(?<![A-Z0-9-]){re.escape(key)}(?!\d)") if key else None
    own = (" ".join(_LINK.sub(r"\1", line).split()) for line in content.partition(CHAT_HEADING)[0].splitlines())
    return [line for line in own if line and not _UNSAID.match(line) and (named is None or named.search(line))]


def _listed(lines: list[str], none: str) -> str:
    shown = [f"- {line.removeprefix('- ')}" for line in lines[:_SHOWN]]
    if len(lines) > _SHOWN:
        shown.append(f"- and {len(lines) - _SHOWN} more")
    return "\n".join(shown) or f"- {none}"


def _differences(old: str, new: str, keys: list[str]) -> tuple[list[str], list[str]]:
    """The lines that were said and the lines that would be said now, where they differ."""
    was, now = [], []
    for key in keys or [None]:
        before, after = _lines(old, key), _lines(new, key)
        was += [line for line in before if line not in after and line not in was]
        now += [line for line in after if line not in before and line not in now]
    return was, now


def answer(
    message: str, brief: PostedBrief, *, today: date, rebuilt: str | None, state_of: Callable[[str], str], movable: tuple[str, ...],
) -> Reply:
    """`rebuilt` is the brief made again now (None when it was not made); `state_of` says what a ticket or risk is now."""
    keys = list(dict.fromkeys(KEY.findall(message)))
    same_day = brief.local_date == today.isoformat()
    states = [state_of(key) for key in keys]
    if rebuilt is not None and _NOT_READ in rebuilt and _NOT_READ not in brief.content:
        rebuilt = None
    chat_note = (
        "The team chat part is copied from the channel's daily summary: reply under that summary and it is checked and corrected there."
        if _MISSING.search(message) else ""
    )
    if same_day and rebuilt is not None:
        was, now = _differences(brief.content, rebuilt, keys)
        if was or now:
            return Reply(CORRECTED, "\n\n".join(filter(None, [
                f"I checked the tracker and the risk log again just now, and they have changed what the {brief.name} says.",
                "It said:\n" + _listed(was, "nothing about this"),
                "Now:\n" + _listed(now, "no longer listed"),
                chat_note,
                f"Here is the {brief.name} as it stands now.\n\n{rebuilt}",
            ])))
    checked = (
        f"I checked the tracker and the risk log again just now and the {brief.name} matches them, so I have not changed it."
        if same_day and rebuilt is not None else
        f"That was the {brief.name} of {date.fromisoformat(brief.local_date):%d %b}, so I have not posted it again. "
        "The next brief shows what has changed since."
        if not same_day else
        f"I could not make the {brief.name} again just now, so I have not changed it."
    )
    prefixes = tuple(f"{prefix}-" for prefix in movable)
    ticket = next((key for key in keys if prefixes and key.startswith(prefixes)), None)
    move = f"If a ticket is out of date there, tell me the new status, for example: move {ticket} to Done." if ticket else ""
    ask = "" if keys or chat_note else "Tell me which ticket or risk you mean, for example DEB-42, and what is different."
    return Reply(UNCHANGED, "\n\n".join(filter(None, [checked, "\n".join(states), move, chat_note, ask])))
