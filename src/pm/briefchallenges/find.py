"""Which messages challenge one of this agent's posted briefs. Nothing here reads a database or the network."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime

from pm.channelbrief.facts import EVENING, MORNING
from pm.chatchanges.messages import ChatMessage

NAMES = {MORNING: "morning brief", EVENING: "end-of-day summary"}
TITLES = {MORNING: "Morning brief — ", EVENING: "End-of-day summary — "}
KEY = re.compile(r"\b[A-Z][A-Z0-9]+-\d+\b")

# DEB reads the same words (its domain.channel_question) and leaves these replies to this agent: change both together.
SPEAKS_OF_THE_BRIEF = re.compile(
    r"\b(?:brief|end[- ]of[- ]day|summary|listed|missing|left (?:\w+ )?out|wrong|incorrect|outdated|not (?:true|right|correct))\b",
    re.IGNORECASE,
)
_FAULTS = re.compile(r"\b(?:listed|missing|left (?:\w+ )?out|wrong|incorrect|outdated)\b", re.IGNORECASE)
_NAMES_A_BRIEF = re.compile(r"\b(?:brief|end[- ]of[- ]day)\b", re.IGNORECASE)
_DISPUTES = re.compile(r"\b(?:not|already|still|done|closed|blocked|fixed|resolved|finished|merged|completed?)\b|n['’]t\b", re.IGNORECASE)
_MOVE_REQUEST = re.compile(r"\bmove\b.*\b[A-Z][A-Z0-9]+-\d+|\b[A-Z][A-Z0-9]+-\d+\b.*\bto (?:done|in progress|to do)\b", re.IGNORECASE)


@dataclass(frozen=True)
class PostedBrief:
    message_id: str
    posted_at: datetime
    kind: str
    local_date: str
    content: str  # the markdown that was posted

    @property
    def name(self) -> str:
        return NAMES[self.kind]


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[*_#`]", "", text).split())


def _heading(content: str, title: str) -> str:
    """Everything up to and including the title: the agent's label, when it has one, and the dated title."""
    before, found, _ = content.partition(title)
    return _plain(before + found) if found else ""


def posted_briefs(messages: list[ChatMessage], sent: list[tuple[str, str, str]]) -> list[PostedBrief]:
    """`sent` holds (kind, local date, content) of the briefs this agent recorded as posted. Returns those found among the
    channel's messages, oldest first. Another agent's brief has another label, so it is not taken for one of these."""
    found = []
    for message in messages:
        if not message.is_bot or message.root_id:
            continue
        text = _plain(message.text)
        for kind, local_date, content in sent:
            heading = _heading(content, TITLES[kind] + local_date)
            if heading and text.startswith(heading):
                found.append(PostedBrief(message.id, message.posted_at, kind, local_date, content))
                break
    return found


def challenged(message: ChatMessage, briefs: list[PostedBrief]) -> PostedBrief | None:
    """The brief this message disputes, or None. A reply under a brief disputes it when it speaks of the brief, or states
    something about a ticket or risk; a new message has to name the brief and fault it. A request to move a ticket is not a challenge."""
    text = message.text
    if message.is_bot or not message.author_id or _MOVE_REQUEST.search(text):
        return None
    if message.root_id:
        brief = next((b for b in briefs if b.message_id == message.root_id), None)
        states = "?" not in text and KEY.search(text) and _DISPUTES.search(text)
        return brief if brief and (SPEAKS_OF_THE_BRIEF.search(text) or states) else None
    if not (_NAMES_A_BRIEF.search(text) and (_FAULTS.search(text) or _DISPUTES.search(text))):
        return None
    earlier = [b for b in briefs if b.posted_at < message.posted_at]
    if re.search(r"\bmorning\b", text, re.IGNORECASE):
        earlier = [b for b in earlier if b.kind == MORNING]
    elif re.search(r"\b(?:evening|end[- ]of[- ]day)\b", text, re.IGNORECASE):
        earlier = [b for b in earlier if b.kind == EVENING]
    return earlier[-1] if earlier else None
