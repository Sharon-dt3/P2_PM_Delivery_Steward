"""Carrying out an approved ticket change or reply, through the same guard as every other write. Used by the look at the channel
(pm.chatchanges.job) and by a retry of one that failed (pm.approval.service)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from spine.approval.proposals import APPROVED, PENDING, Proposal, ProposalStore
from spine.approval.write_guard import guarded_send

from pm.adapters.tracker import Tracker
from pm.approval.audit import AUTO_APPROVER, write_audit
from pm.chatchanges.store import ChangeStore

CHANGE_TYPE, REPLY_TYPE = "chat_ticket_change", "chat_change_reply"

logger = logging.getLogger("pm.chatchanges")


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


def approve_now(kind: str, key: str, payload: dict, source: str, model: dict, *, db_path: str | Path) -> Proposal:
    """The system's own approval: the person's message is the instruction (a change), or what is answered (a reply)."""
    proposals = ProposalStore(db_path)
    proposal = proposals.create(type=kind, payload=payload, original_model_output=model, source_refs=[source], idempotency_key=key)
    if proposal.status == PENDING:
        proposal = proposals.approve(proposal.id, approver_id=AUTO_APPROVER)
        write_audit(db_path, actor=AUTO_APPROVER, action="proposal.approved", proposal_id=proposal.id, details={"type": kind})
    return proposal


def send_replies(
    answers: ChangeStore, channel_id: str, *, send_reply: Callable[[str, str, str], object], db_path: str | Path,
    key_prefix: str, max_attempts: int,
) -> None:
    """Post every answer written and not yet sent, each in its thread; one that fails is tried again on the next look."""
    for answer in answers.unsent(max_attempts):
        source = f"teams:{channel_id}:{answer.message_id}"
        payload = {"target_channel": channel_id, "reply_to": answer.reply_to, "content": answer.text}
        proposal = approve_now(REPLY_TYPE, f"{key_prefix}:{source}", payload, source, {}, db_path=db_path)
        if proposal.status != APPROVED:  # it went, and the store was not told
            answers.sent(answer.message_id)
            continue
        try:
            reply(proposal, send_reply=send_reply, store=ProposalStore(db_path), db_path=db_path, actor=AUTO_APPROVER)
        except Exception as exc:  # noqa: BLE001 - tried again on the next look
            logger.warning("chat_reply_not_sent message=%s error=%s", answer.message_id, type(exc).__name__)
            answers.tried(answer.message_id)
            continue
        answers.sent(answer.message_id)
