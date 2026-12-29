"""Risks the last posted morning brief listed as open that the risk log now shows closed or mitigated, so that the next brief says so, once.

The posted brief is the memory: there is no file of its own, and it does not matter how the entry was closed (a person's close command, an approved
proposal, a hand edit of the log). A brief is compared with the last one posted to its channel before its day, so a second run on one day says the
same, and the next day says nothing more about them."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from spine.approval.proposals import APPLIED, ProposalStore

from pm.adapters.risk_log import Risk, RiskLogMock
from pm.approval.proposals import BRIEF_PROPOSAL_TYPE
from pm.channelbrief.tracker_section import TrackerSection

logger = logging.getLogger(__name__)

OPEN_HEADING = "## Open risks"
HEADING = "## Closed since the last brief"
_LISTED = re.compile(r"^- (RISK-\d+):", re.MULTILINE)


def listed_open(content: str) -> tuple[str, ...]:
    """The risk ids under a brief's open-risks heading."""
    _, found, after = content.partition(OPEN_HEADING)
    return tuple(_LISTED.findall(after.split("\n## ", 1)[0])) if found else ()


def _last_posted(db_path: str | Path, channel_id: str, day: str) -> str:
    """The content of the latest brief posted to the channel before `day` that says anything about risks."""
    posted = [
        (str(p.payload.get("local_date", "")), str(p.payload.get("content", "")))
        for p in ProposalStore(db_path).list_by_status(APPLIED)
        if p.type == BRIEF_PROPOSAL_TYPE and p.payload.get("channel_id") == channel_id
    ]
    earlier = [(on, content) for on, content in posted if on < day and (OPEN_HEADING in content or HEADING in content)]
    return max(earlier)[1] if earlier else ""


def closed_since(db_path: str | Path, channel_id: str, day: str, risks: Sequence[Risk]) -> list[Risk]:
    now = {risk.id: risk for risk in risks}
    return [now[i] for i in listed_open(_last_posted(db_path, channel_id, day)) if i in now and now[i].status != "open"]


def block(risks: Sequence[Risk]) -> str:
    return "\n".join([f"{HEADING} ({len(risks)})", *(f"- {r.id}: {' '.join(r.title.split())} ({r.status})" for r in risks)])


def with_closed_risks(section: TrackerSection, db_path: str | Path, channel_id: str, day: str) -> TrackerSection:
    """The morning section with the risks closed since the channel's last brief after it. Unchanged when there are none, and when they cannot be
    told: the brief must still go out."""
    try:
        closed = closed_since(db_path, channel_id, day, RiskLogMock(db_path=db_path).list_risks())
    except Exception as exc:  # noqa: BLE001 - said in the log; the brief goes out without the line
        logger.warning("closed_risks_unread error=%s: %s", type(exc).__name__, exc)
        return section
    return replace(section, content=f"{section.content}\n\n{block(closed)}", has_news=True) if closed else section
