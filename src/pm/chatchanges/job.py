"""One look at a channel for ticket changes asked for in it.

A move is recorded like any other write: a proposal the system approves at once (the person's message is the instruction), then the
guarded write. Nothing is looked at while DEB's kill switch is pressed, or when the agent is not posting for real (log-only): a ticket
is never moved by an agent that cannot say it did. Never raises.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path

from spine.approval.kill_switch import kill_switch_pressed
from spine.approval.proposals import APPROVED, PENDING, Proposal, ProposalStore

from pm.adapters.tracker import ItemNotFoundError, Tracker
from pm.approval.audit import AUTO_APPROVER, write_audit
from pm.chatchanges import apply
from pm.chatchanges.apply import CHANGE_TYPE, REPLY_TYPE
from pm.chatchanges.claims import claim
from pm.chatchanges.decide import ALREADY, ASK, MOVE, choose
from pm.chatchanges.judge import ChangeDraft, Request, checked, judge, worth_asking
from pm.chatchanges.messages import ChatMessage, read_channel, thread_before
from pm.chatchanges.store import ANSWERED, FAILED, IGNORED, ChangeStore
from pm.chatchanges.store import PENDING as WAITING

logger = logging.getLogger("pm.chatchanges")

LOOK_BACK = timedelta(hours=6)  # an older request is not acted on: the ticket may have moved on since
MAX_JUDGE_ATTEMPTS, MAX_SEND_ATTEMPTS = 5, 24
MAX_TICKETS = 10
NOTE_QUOTE = 300


class _Channel:
    def __init__(self, channel_id: str, *, db_path, tracker: Tracker, gateway, send_reply: Callable[[str, str, str], object]) -> None:
        self.channel_id, self.db_path, self.tracker, self.gateway, self.send_reply = channel_id, db_path, tracker, gateway, send_reply
        self.store = ChangeStore(db_path, channel_id)
        self.proposals = ProposalStore(db_path)

    # -- one message -----------------------------------------------------

    def handle(self, message: ChatMessage, thread: str, tried: int) -> None:
        prefixes = self.tracker.change_prefixes()
        if not worth_asking(message.text, prefixes):
            return
        try:
            draft = judge(self.gateway, message.text, thread)
        except Exception as exc:  # noqa: BLE001 - tried again on the next look
            logger.warning("chat_change_not_judged message=%s error=%s", message.id, type(exc).__name__)
            self.store.save(message.id, WAITING if tried + 1 < MAX_JUDGE_ATTEMPTS else FAILED, attempts=tried + 1)
            return
        requests = checked(draft, message.text, thread, prefixes)
        lines = self._answers(message, requests, draft)
        if lines:
            self.store.save(message.id, ANSWERED, reply_to=message.root_id or message.id, answer="\n\n".join(lines))
        else:
            self.store.save(message.id, IGNORED)

    def _answers(self, message: ChatMessage, requests: list[Request], draft: ChangeDraft) -> list[str]:
        numbered = [r for r in requests if r.ticket]
        if requests and not numbered:
            if not any(r.group for r in requests):
                return []  # neither a ticket nor a status to move to: most likely not about a ticket at all
            if not claim(self.channel_id, message.id, "?"):
                return []
            example = f"{self.tracker.change_prefixes()[0]}-42"
            return [f"I have not changed any ticket. Which one do you mean? Send its number and the new status, for example: move {example} to In Progress."]
        lines = []
        for request in numbered[:MAX_TICKETS]:
            if claim(self.channel_id, message.id, request.ticket):
                try:
                    lines.append(self._change(message, request, draft))
                except ItemNotFoundError:
                    lines.append(f"I could not find {request.ticket}, so I have not changed anything.")
                except Exception as exc:  # noqa: BLE001 - said to the person; one ticket must not stop the others
                    logger.warning("chat_change_failed ticket=%s error=%s: %s", request.ticket, type(exc).__name__, exc)
                    lines.append(f"I could not change {request.ticket}: {str(exc)[:200]}")
        if len(numbered) > MAX_TICKETS:
            lines.append(f"I take {MAX_TICKETS} tickets at a time; please send the rest again.")
        return lines

    def _change(self, message: ChatMessage, request: Request, draft: ChangeDraft) -> str:
        ticket = request.ticket
        current = self.tracker.current_status(ticket)
        if not self.tracker.is_project_member(ticket, email=message.author_email, name=message.author_name):
            return f"I have not changed {ticket}: I could not confirm that you are on its project."
        choice = choose(request.words, request.group, current, self.tracker.status_moves(ticket))
        if choice.kind == ALREADY:
            return f"{ticket} is already {choice.target}, so I have not changed it."
        options = ", ".join(choice.options) or "nothing from here"
        if choice.kind == ASK:
            return f"I have not changed {ticket}, which is {current.name} now. Which status do you mean? It can go to: {options}."
        if choice.kind != MOVE:
            return f"I have not changed {ticket}: it cannot go there from {current.name}. It can go to: {options}."
        self._move(message, ticket, current.name, choice.target, draft)
        who = message.author_name or "a channel member"
        note = f"Moved from {current.name} to {choice.target} by DEB, asked by {who} in Teams: “{message.text[:NOTE_QUOTE]}”"
        done = f"{ticket} moved from {current.name} to {choice.target}."
        try:
            self.tracker.add_change_note(ticket, note)
        except Exception as exc:  # noqa: BLE001 - the move is made; only the note is missing
            logger.warning("chat_change_note_missing ticket=%s error=%s: %s", ticket, type(exc).__name__, exc)
            return f"{done} I could not add a comment on the ticket saying who asked."
        return done

    def _approved(self, kind: str, key: str, payload: dict, source: str, model: dict) -> Proposal:
        """The system's own approval: the person's message is the instruction (a change), or the answer to it (a reply)."""
        proposal = self.proposals.create(type=kind, payload=payload, original_model_output=model, source_refs=[source], idempotency_key=key)
        if proposal.status == PENDING:
            proposal = self.proposals.approve(proposal.id, approver_id=AUTO_APPROVER)
            write_audit(self.db_path, actor=AUTO_APPROVER, action="proposal.approved", proposal_id=proposal.id, details={"type": kind})
        return proposal

    def _move(self, message: ChatMessage, ticket: str, before: str, after: str, draft: ChangeDraft) -> None:
        source = f"teams:{self.channel_id}:{message.id}"
        payload = {"ticket": ticket, "from": before, "to": after, "asked_by": message.author_id, "target_channel": self.channel_id}
        proposal = self._approved(CHANGE_TYPE, f"chat-change:{source}:{ticket}", payload, source, draft.model_dump())
        apply.move(proposal, tracker=self.tracker, store=self.proposals, db_path=self.db_path, actor=AUTO_APPROVER)

    # -- the answers -----------------------------------------------------

    def send_waiting(self) -> None:
        for answer in self.store.unsent(MAX_SEND_ATTEMPTS):
            source = f"teams:{self.channel_id}:{answer.message_id}"
            payload = {"target_channel": self.channel_id, "reply_to": answer.reply_to, "content": answer.text}
            proposal = self._approved(REPLY_TYPE, f"chat-change-reply:{source}", payload, source, {})
            if proposal.status != APPROVED:  # it went, and the store was not told
                self.store.sent(answer.message_id)
                continue
            try:
                apply.reply(proposal, send_reply=self.send_reply, store=self.proposals, db_path=self.db_path, actor=AUTO_APPROVER)
            except Exception as exc:  # noqa: BLE001 - tried again on the next look
                logger.warning("chat_change_reply_not_sent message=%s error=%s", answer.message_id, type(exc).__name__)
                self.store.tried(answer.message_id)
                continue
            self.store.sent(answer.message_id)


def run_chat_change_tick(
    channel_id: str, *, db_path: str | Path, tracker: Tracker, database: str | Path, gateway,
    send_reply: Callable[[str, str, str], object], live: bool, now: datetime | None = None,
) -> None:
    try:
        if not live or kill_switch_pressed() or not tracker.change_prefixes():
            return
        now = now or datetime.now(timezone.utc)
        channel = _Channel(channel_id, db_path=db_path, tracker=tracker, gateway=gateway, send_reply=send_reply)
        since = max(channel.store.watching_since(now), now - LOOK_BACK)
        messages = read_channel(database, channel_id)
        done = channel.store.dealt_with()
        for message in messages:
            outcome, tried = done.get(message.id, (None, 0))
            if message.is_bot or not message.author_id or message.posted_at <= since or outcome not in (None, WAITING):
                continue
            try:
                channel.handle(message, thread_before(messages, message), tried)
            except Exception as exc:  # noqa: BLE001 - one message must not stop the others
                logger.warning("chat_change_message_failed message=%s error=%s: %s", message.id, type(exc).__name__, exc)
        channel.send_waiting()
    except Exception as exc:  # noqa: BLE001 - the watcher goes on to the next channel and the next minute
        logger.warning("chat_change_tick_failed channel=%s error=%s: %s", channel_id, type(exc).__name__, exc)
