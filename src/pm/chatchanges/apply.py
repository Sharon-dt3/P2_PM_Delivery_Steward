"""Carrying out an approved ticket change or reply, through the same guard as every other write. Used by the look at the channel
(pm.chatchanges.job) and by a retry of one that failed (pm.approval.service)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from spine.approval.proposals import Proposal, ProposalStore
from spine.approval.write_guard import guarded_send

from pm.adapters.tracker import Tracker
from pm.approval.audit import write_audit

CHANGE_TYPE, REPLY_TYPE = "chat_ticket_change", "chat_change_reply"


class TicketMovedError(RuntimeError):
    """The ticket is no longer in the status the change was asked from."""


def move(proposal: Proposal, *, tracker: Tracker, store: ProposalStore, db_path: str | Path, actor: str) -> None:
    """Move the ticket as the proposal says. A ticket already where it was asked to go is left there and recorded as done."""
    ticket, before, after = proposal.payload["ticket"], proposal.payload["from"], proposal.payload["to"]
    now = tracker.current_status(ticket).name
    if now not in (before, after):
        raise TicketMovedError(f"{ticket} is {now} now, not {before}, so it was not moved")
    guarded_send(proposal.id, action_type="tracker_write", target=ticket,
                 send_fn=lambda: None if now == after else tracker.transition(ticket, after), store=store, db_path=db_path)
    write_audit(db_path, actor=actor, action="proposal.applied", proposal_id=proposal.id,
                details={"target": "tracker", "ticket": ticket, "from": before, "to": after})


def reply(proposal: Proposal, *, send_reply: Callable[[str, str, str], object], store: ProposalStore, db_path: str | Path, actor: str) -> None:
    channel, under, content = proposal.payload["target_channel"], proposal.payload["reply_to"], proposal.payload["content"]
    guarded_send(proposal.id, action_type="channel_reply", target=channel, send_fn=lambda: send_reply(channel, under, content),
                 store=store, db_path=db_path)
    write_audit(db_path, actor=actor, action="proposal.sent", proposal_id=proposal.id, details={"target": channel})
