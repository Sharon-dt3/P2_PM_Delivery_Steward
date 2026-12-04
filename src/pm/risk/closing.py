"""One proposal to close each open risk-log entry whose item is no longer blocked (pm.risk.resolved). Written by code: no model is asked.

A proposal is only a question. Nothing here changes the risk log: approving it does, through the approval gate (pm.approval.risk_close_apply), which
looks at the item again first. It is never auto-approved. Asked once per time the item leaves `blocked`: a rejected one stays rejected until the item is
blocked and unblocked again, and an entry with a question already waiting is not asked about twice.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from spine.approval.proposals import APPROVED, PENDING, ProposalStore

from pm.adapters.risk_log import Risk
from pm.adapters.tracker import Tracker
from pm.approval.audit import AGENT, write_audit
from pm.mirror.hook import mirrored
from pm.risk.resolved import Resolved, find_resolved
from pm.state.snapshot import ProjectSnapshot
from pm.storage.db import DEFAULT_DB_PATH

RISK_CLOSE_PROPOSAL_TYPE = "risk_log_close"


@dataclass(frozen=True)
class ClosingResult:
    risk_id: str
    item_id: str
    proposal_id: str


def _content(found: Resolved) -> str:
    risk, item = found.risk, found.item
    return (
        f"Close {risk.id}?\n"
        f'{item.id} "{" ".join(item.title.split())}" is no longer blocked. It left blocked on {found.left_on}; its status is now "{found.status_now}".\n'
        f"Risk log entry: {risk.id} ({risk.severity}, opened {risk.opened_at}): {risk.title}\n"
        "Approving marks the entry closed: it stays in the log, and leaves the morning brief and the weekly report.\n"
        "Rejecting keeps it open; you are asked again only if the item is blocked and unblocked again."
    )


def _already_waiting(store: ProposalStore) -> set[str]:
    """The risk ids with a closing question not yet carried out or rejected."""
    return {
        p.payload.get("risk_id") for status in (PENDING, APPROVED) for p in store.list_by_status(status) if p.type == RISK_CLOSE_PROPOSAL_TYPE
    }


@mirrored
def propose_closing(
    snapshot: ProjectSnapshot, risks: list[Risk], tracker: Tracker, *, db_path: str | Path = DEFAULT_DB_PATH,
) -> list[ClosingResult]:
    """The proposals made by THIS call. `risks`: the log's own entries, so one a person already closed there is not asked about."""
    store = ProposalStore(db_path)
    waiting = _already_waiting(store)
    made = []
    for found in find_resolved(snapshot, risks, tracker):
        risk_id, item_id = found.risk.id, found.item.id
        key = f"{RISK_CLOSE_PROPOSAL_TYPE}:{risk_id}:{found.left_at}"
        if risk_id in waiting or store.get_by_idempotency_key(key) is not None:
            continue
        content = _content(found)
        proposal = store.create(
            type=RISK_CLOSE_PROPOSAL_TYPE,
            payload={
                "risk_id": risk_id, "item_id": item_id, "risk_title": found.risk.title, "left_on": found.left_on, "status_now": found.status_now,
                "content": content, "local_date": found.left_on, "channel_id": snapshot.channel.channel_id,
                "target_channel": snapshot.channel.channel_id, "snapshot_taken_at": snapshot.taken_at,
            },
            original_model_output={"content": content},
            source_refs=[f"item:{item_id}", f"risk:{risk_id}"],
            idempotency_key=key,
        )
        write_audit(db_path, actor=AGENT, action="proposal.created", proposal_id=proposal.id,
                    details={"type": RISK_CLOSE_PROPOSAL_TYPE, "item": item_id, "risk": risk_id, "left_blocked": found.left_at})
        made.append(ClosingResult(risk_id, item_id, proposal.id))
    return made
