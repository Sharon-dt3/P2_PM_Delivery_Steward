"""What a message asks for, as the model reads it, kept only as far as the message itself bears it out."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field
from spine.llm.structured import generate_structured
from spine.prompts.registry import PromptRegistry

CAPABILITY = "pm36_chat_ticket_change"
_ANY_ID = re.compile(r"(?<![A-Za-z0-9-])[A-Za-z][A-Za-z0-9]+-\d+(?![A-Za-z0-9-])")
_CHANGE_WORDS = re.compile(r"\b(move|moved|mark|set|change|close|closed|resolve|resolved|reopen|unblock|unblocked|block|blocked|status|done|progress|review|backlog)\b", re.IGNORECASE)


class Wanted(BaseModel):
    ticket: str = Field(default="", description="the ticket number the change is for, exactly as written; empty when none is given")
    words: str = Field(default="", description="the exact words of the message that name the status to move TO; empty when it names none")
    status: Literal["backlog", "in_progress", "in_review", "blocked", "done", "unclear"] = "unclear"


class ChangeDraft(BaseModel):
    kind: Literal["change", "other"]
    changes: list[Wanted] = Field(default_factory=list)


@dataclass(frozen=True)
class Request:
    ticket: str | None  # None: a change was asked for but no ticket can be told
    words: str
    group: str | None  # P2's word for the status asked for; None: unclear


def ids_of(text: str, prefixes: tuple[str, ...]) -> list[str]:
    """The ticket numbers of these projects that a text names, in capitals, each once."""
    wanted = {p.upper() for p in prefixes}
    return list(dict.fromkeys(i.upper() for i in _ANY_ID.findall(text) if i.upper().rpartition("-")[0] in wanted))


def worth_asking(text: str, prefixes: tuple[str, ...]) -> bool:
    """Whether the message could ask for a move here, so that the rest of the chat is never sent to the model. A message that
    names only other projects' tickets is another agent's."""
    if ids_of(text, prefixes):
        return True
    return not _ANY_ID.search(text) and bool(_CHANGE_WORDS.search(text))


def judge(gateway, text: str, thread: str, registry: PromptRegistry | None = None) -> ChangeDraft:
    prompt = (registry or PromptRegistry()).get(CAPABILITY).text
    filled = prompt.replace("{thread}", thread or "(none)").replace("{message}", text)
    return generate_structured(gateway, filled, ChangeDraft)


def checked(draft: ChangeDraft, text: str, thread: str, prefixes: tuple[str, ...]) -> list[Request]:
    """A ticket counts when the message names it, or, naming none, replies in a thread that names only that one. A status counts
    when its words are in the message."""
    if draft.kind != "change":
        return []
    named, around = ids_of(text, prefixes), ids_of(thread, prefixes)
    found: dict[str | None, Request] = {}
    for wanted in draft.changes:
        ticket = wanted.ticket.strip().upper()
        if _ANY_ID.fullmatch(ticket) and not ids_of(ticket, prefixes):
            continue  # another project's ticket: not this agent's to move, and not a question for the person
        known = ticket in named or (not _ANY_ID.search(text) and around == [ticket])
        words = wanted.words.strip()
        if not words or words.lower() not in text.lower():
            words = ""
        group = wanted.status if words and wanted.status != "unclear" else None
        found.setdefault(ticket if known else None, Request(ticket if known else None, words, group))
    return list(found.values())
