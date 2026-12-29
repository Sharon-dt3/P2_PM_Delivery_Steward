"""Risks closed since the channel's last morning brief, so that the next one says so, once.

Two things tell of a closing, and there is no file of its own. The audit records a person's close command and an approved closing proposal: those made
since the last posted brief count, whether or not that brief listed the risk (a brief made while no sprint runs lists none). A hand edit of the log
leaves no record, so a risk the last posted brief listed as open that the log no longer shows open counts too. A brief is compared with the last one
posted to its channel before its day, so a second run on one day says the same, and the next day says nothing more about them."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path

from spine.approval.proposals import APPLIED, Proposal, ProposalStore

from pm.adapters.risk_log import Risk, RiskLogMock
from pm.approval.proposals import BRIEF_PROPOSAL_TYPE
from pm.risk.closing import RISK_CLOSE_PROPOSAL_TYPE
from pm.storage.db import get_connection

logger = logging.getLogger(__name__)

OPEN_HEADING = "## Open risks"
HEADING = "## Closed since the last brief"
_LISTED = re.compile(r"^- (RISK-\d+):", re.MULTILINE)


def listed_open(content: str) -> tuple[str, ...]:
    """The risk ids under a brief's open-risks heading."""
    _, found, after = content.partition(OPEN_HEADING)
    return tuple(_LISTED.findall(after.split("\n## ", 1)[0])) if found else ()


def _posted_before(db_path: str | Path, channel_id: str, day: str) -> list[Proposal]:
    """The morning briefs posted to the channel before `day`, the latest first."""
    briefs = [
        p for p in ProposalStore(db_path).list_by_status(APPLIED)
        if p.type == BRIEF_PROPOSAL_TYPE and p.payload.get("channel_id") == channel_id and str(p.payload.get("local_date", "")) < day
    ]
    return sorted(briefs, key=lambda p: str(p.payload.get("local_date", "")), reverse=True)


def _recorded(db_path: str | Path, since: str) -> list[str]:
    """The risk ids the audit shows were closed after `since`: by a person's close command, or by approving a closing proposal."""
    conn = get_connection(db_path)
    try:
        rows = conn.execute(
            "SELECT entity_id, created_at FROM audit WHERE action = 'risk.closed'"
            " UNION ALL SELECT json_extract(p.payload, '$.risk_id'), a.created_at FROM proposals p JOIN audit a ON a.entity_id = p.id"
            " WHERE p.type = ? AND p.status = ? AND a.action = 'proposal.approved'",
            (RISK_CLOSE_PROPOSAL_TYPE, APPLIED),
        ).fetchall()
    finally:
        conn.close()
    after = _instant(since)
    return [str(risk_id) for risk_id, at in rows if _instant(at) > after]


def _instant(text: str) -> datetime:
    moment = datetime.fromisoformat(str(text))
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def closed_since(db_path: str | Path, channel_id: str, day: str, risks: Sequence[Risk]) -> list[Risk]:
    briefs = _posted_before(db_path, channel_id, day)
    if not briefs:
        return []
    spoke = next((c for p in briefs if OPEN_HEADING in (c := str(p.payload.get("content", ""))) or HEADING in c), "")
    now = {risk.id: risk for risk in risks}
    ids = dict.fromkeys([*listed_open(spoke), *_recorded(db_path, str(briefs[0].created_at))])
    return [now[i] for i in ids if i in now and now[i].status != "open"]


def block(risks: Sequence[Risk]) -> str:
    return "\n".join([f"{HEADING} ({len(risks)})", *(f"- {r.id}: {' '.join(r.title.split())} ({r.status})" for r in risks)])


def closed_block(db_path: str | Path, channel_id: str, day: str) -> str:
    """What the morning brief says about closed risks: "" when there is nothing to say, and when it cannot be told (the brief must still go out)."""
    try:
        closed = closed_since(db_path, channel_id, day, RiskLogMock(db_path=db_path).list_risks())
    except Exception as exc:  # noqa: BLE001 - said in the log; the brief goes out without the line
        logger.warning("closed_risks_unread error=%s: %s", type(exc).__name__, exc)
        return ""
    return block(closed) if closed else ""
