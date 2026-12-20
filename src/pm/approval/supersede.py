"""A newer proposal for the same channel and kind supersedes an older one nobody decided.

A morning brief, an end-of-day summary, a weekly post or a weekly draft for a day or week that has been
followed by a newer one for the same channel is out of date: posting it would tell the team what is
no longer true, and it would sit pending for ever. When the newer proposal is made, the older ones that
are still pending are rejected by the system, with the proposal that replaced them named in the audit.

Only these kinds are superseded, and only by a later day or week of the same channel and the same
kind. A risk entry, a tracker change, a nudge or an escalation is never touched: it is about a thing,
not a day, and a person decides it. Proposals already decided are left exactly as they are.
"""

from __future__ import annotations

from pathlib import Path

from spine.approval.proposals import PENDING, IllegalTransitionError, Proposal, ProposalStore

from pm.approval.audit import write_audit
from pm.approval.proposals import (
    BRIEF_PROPOSAL_TYPE,
    EOD_PROPOSAL_TYPE,
    WEEKLY_PUBLISH_PROPOSAL_TYPE,
    WEEKLY_REPORT_PROPOSAL_TYPE,
)

SUPERSEDER = "system:superseded"  # the actor recorded when a newer proposal replaces an older one
SUPERSEDABLE = frozenset({BRIEF_PROPOSAL_TYPE, EOD_PROPOSAL_TYPE, WEEKLY_PUBLISH_PROPOSAL_TYPE, WEEKLY_REPORT_PROPOSAL_TYPE})


def _same_kind(a: Proposal, b: Proposal) -> bool:
    """The same type, for the same channel, of the same kind of summary (a tracker-change summary is not an end-of-day one)."""
    return (
        a.type == b.type
        and a.payload.get("target_channel") == b.payload.get("target_channel")
        and a.payload.get("kind") == b.payload.get("kind")
    )


def _older(proposal: Proposal, newer: Proposal) -> bool:
    day, newest = proposal.payload.get("local_date"), newer.payload.get("local_date")
    return isinstance(day, str) and isinstance(newest, str) and day < newest  # ISO dates compare as text


def supersede_older(newer: Proposal, *, db_path: str | Path) -> list[str]:
    """Reject the pending proposals this one replaces, and say which. Nothing else is changed."""
    if newer.type not in SUPERSEDABLE:
        return []
    store = ProposalStore(db_path)
    rejected: list[str] = []
    for old in store.list_by_status(PENDING):
        if old.id == newer.id or not _same_kind(old, newer) or not _older(old, newer):
            continue
        try:
            store.reject(old.id, approver_id=SUPERSEDER)
        except IllegalTransitionError:  # decided by a person between the listing and now: theirs stands
            continue
        write_audit(
            db_path, actor=SUPERSEDER, action="proposal.superseded", proposal_id=old.id,
            details={"superseded_by": newer.id, "type": old.type, "local_date": old.payload.get("local_date")},
        )
        rejected.append(old.id)
    return rejected
