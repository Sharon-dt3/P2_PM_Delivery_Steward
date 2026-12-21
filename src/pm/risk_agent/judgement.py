"""A model's judgement of one open risk, kept only as far as the checks in code allow.

The model is asked whether the risk is still real, whether anyone needs asking, whom, how urgently and in what words. None of it is kept on its
word. A fact it cites must be one it was shown and a quote must be found in that fact (12 characters or more, after the same tidying the
facts had). A nudge needs a person who can be asked (the item's assignee), an escalation goes to the lead, and neither stands without evidence
that checks out, enough confidence, and enough quiet on the item. Otherwise the action becomes "wait" with the reason. "Resolved" needs a
cited fact about the item itself, not only the risk entry.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field

from pm.risk_agent.situation import ASSIGNEE, LEAD, Situation, plain_text

MIN_QUOTE_CHARS = 12
MIN_CONFIDENCE = 0.5
NUDGE_AFTER_QUIET_HOURS = 24.0
ESCALATE_AFTER_QUIET_HOURS = 72.0
"""Floors that hold whatever the model says: nobody is asked about a risk whose item moved or was discussed a few hours ago."""
WORDING_LIMIT = 600

ACTIONS = ("none", "wait", "nudge", "escalate")


class DraftEvidence(BaseModel):
    fact_id: str
    quote: str


class RiskJudgementDraft(BaseModel):
    status: Literal["open", "resolved", "not_a_risk"]
    action: Literal["none", "wait", "nudge", "escalate"]
    who: str | None = None
    urgency: Literal["low", "normal", "high"] = "normal"
    wording: str = ""
    evidence: list[DraftEvidence] = []
    confidence: float = Field(ge=0.0, le=1.0)
    why: str = ""


@dataclass(frozen=True)
class Evidence:
    fact_id: str
    quote: str


@dataclass(frozen=True)
class Judgement:
    risk_id: str
    status: str
    action: str
    who: str | None
    urgency: str
    wording: str
    evidence: tuple[Evidence, ...]
    confidence: float
    why: str
    note: str


def _trimmed(wording: str) -> str:
    text = wording.strip()
    if len(text) <= WORDING_LIMIT:
        return text
    cut = text[:WORDING_LIMIT]
    end = max(cut.rfind(". "), cut.rfind("? "), cut.rfind("! "), cut.rfind("."), cut.rfind("?"), cut.rfind("!"))
    return cut[: end + 1] if end > 0 else cut


def _checked_evidence(draft: RiskJudgementDraft, situation: Situation) -> tuple[Evidence, ...]:
    shown, kept = situation.said(), []
    for item in draft.evidence:
        fact = shown.get(item.fact_id)
        quote = plain_text(item.quote)
        if fact is not None and len(quote) >= MIN_QUOTE_CHARS and quote in fact.text:
            kept.append(Evidence(item.fact_id, quote))
    return tuple(kept)


def _held_back(draft: RiskJudgementDraft, situation: Situation, evidence: tuple[Evidence, ...]) -> str | None:
    """Why a nudge or escalation cannot stand, or None when it can."""
    if not evidence:
        return "no evidence that checks out"
    if draft.confidence < MIN_CONFIDENCE:
        return "not sure enough"
    quiet = situation.quiet_hours
    if draft.action == "nudge":
        if ASSIGNEE not in situation.people.values():
            return "the risk has no assignee to ask"
        if quiet is None or quiet < NUDGE_AFTER_QUIET_HOURS:
            return "the item was active too recently to nudge"
    if draft.action == "escalate":
        if LEAD not in situation.people.values():
            return "there is no lead to tell"
        if quiet is None or quiet < ESCALATE_AFTER_QUIET_HOURS:
            return "the item was active too recently to escalate"
    return None


def _recipient(action: str, situation: Situation) -> str | None:
    wanted = ASSIGNEE if action == "nudge" else LEAD
    return next((person for person, role in situation.people.items() if role == wanted), None)


def check(draft: RiskJudgementDraft, situation: Situation) -> Judgement:
    """The draft, kept only as far as it checks out."""
    evidence = _checked_evidence(draft, situation)
    status, action, note = draft.status, draft.action, ""
    if status == "resolved" and not any(e.fact_id.split(":")[0] in ("item", "move", "comment") for e in evidence):
        status, note = "open", "said resolved, but cites nothing about the item that checks out"
    if status != "open":
        action = "none"
    elif action == "none":
        action = "wait"
    elif action in ("nudge", "escalate"):
        problem = _held_back(draft, situation, evidence)
        if problem:
            action, note = "wait", f"{draft.action} held back: {problem}"
    who = _recipient(action, situation) if action in ("nudge", "escalate") else None
    wording = _trimmed(draft.wording) if who else ""
    return Judgement(
        situation.risk.id, status, action if who or action not in ("nudge", "escalate") else "wait", who, draft.urgency, wording,
        evidence, draft.confidence, draft.why.strip()[:300], note,
    )
