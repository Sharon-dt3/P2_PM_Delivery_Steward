"""One look at a channel for challenges to this agent's briefs.

The answer goes out like every other write: a proposal the system approves at once, then the guarded send. Nothing is looked
at while DEB's kill switch is pressed or when the agent is not posting for real. Never raises.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from spine.approval.kill_switch import kill_switch_pressed
from spine.approval.proposals import APPLIED, ProposalStore

from pm.adapters.risk_log import RiskLogMock, RiskNotFoundError
from pm.adapters.tracker import ItemNotFoundError, Tracker
from pm.approval.proposals import BRIEF_PROPOSAL_TYPE, EOD_PROPOSAL_TYPE
from pm.briefchallenges.answer import answer
from pm.briefchallenges.find import PostedBrief, challenged, posted_briefs
from pm.channelbrief.facts import EVENING, MORNING
from pm.chatchanges.apply import send_replies
from pm.chatchanges.messages import ChatMessage, read_channel
from pm.chatchanges.store import (
    ANSWERED,
    FAILED,
    IGNORED,
    PENDING,
    BriefChallengeStore,
    ChangeStore,
)

logger = logging.getLogger("pm.briefchallenges")

LOOK_BACK = timedelta(hours=24)
MAX_ATTEMPTS, MAX_SEND_ATTEMPTS = 5, 24
_KINDS = {BRIEF_PROPOSAL_TYPE: MORNING, EOD_PROPOSAL_TYPE: EVENING}


def _sent(db_path: str | Path, channel_id: str) -> list[tuple[str, str, str]]:
    return [
        (_KINDS[p.type], str(p.payload.get("local_date", "")), str(p.payload.get("content", "")))
        for p in ProposalStore(db_path).list_by_status(APPLIED)
        if p.type in _KINDS and p.payload.get("target_channel") == channel_id
    ]


def _state(tracker: Tracker, db_path: str | Path) -> Callable[[str], str]:
    def state_of(key: str) -> str:
        try:
            if key.startswith("RISK-"):
                return f"{key} is {RiskLogMock(db_path=db_path).get_risk(key).status} in the risk log."
            item = tracker.get_item(key)
        except (ItemNotFoundError, RiskNotFoundError):
            return f"I could not find {key}."
        return f"{key} is {item.status_label or item.status} in the tracker."

    return state_of


def run_brief_challenge_tick(
    channel_id: str, *, db_path: str | Path, tracker: Tracker, database: str | Path, timezone_name: str,
    rebuild: Callable[[PostedBrief, datetime], str | None], send_reply: Callable[[str, str, str], object], live: bool,
    now: datetime | None = None,
) -> None:
    try:
        if not live or kill_switch_pressed():
            return
        now = now or datetime.now(timezone.utc)
        store = BriefChallengeStore(db_path, channel_id)
        since = max(store.watching_since(now), now - LOOK_BACK)
        messages = read_channel(database, channel_id)
        briefs = posted_briefs(messages, _sent(db_path, channel_id))
        done = store.dealt_with()
        moved = {ident for ident, (outcome, _) in ChangeStore(db_path, channel_id).dealt_with().items() if outcome == ANSWERED}
        for message in messages:
            outcome, tried = done.get(message.id, (None, 0))
            if message.posted_at <= since or outcome not in (None, PENDING) or message.id in moved:
                continue
            brief = challenged(message, briefs)
            if brief is not None:
                _handle(store, message, brief, tried, now=now, timezone_name=timezone_name, rebuild=rebuild,
                        state_of=_state(tracker, db_path), movable=tracker.change_prefixes())
        send_replies(
            store, channel_id, send_reply=send_reply, db_path=db_path, key_prefix="brief-challenge-reply",
            max_attempts=MAX_SEND_ATTEMPTS,
        )
    except Exception as exc:  # noqa: BLE001 - the watcher goes on to the next channel and the next minute
        logger.warning("brief_challenge_tick_failed channel=%s error=%s: %s", channel_id, type(exc).__name__, exc)


def _handle(store, message: ChatMessage, brief: PostedBrief, tried: int, *, now, timezone_name, rebuild, state_of, movable) -> None:
    try:
        today = now.astimezone(ZoneInfo(timezone_name)).date()
        rebuilt = rebuild(brief, now) if brief.local_date == today.isoformat() else None
        reply = answer(message.text, brief, today=today, rebuilt=rebuilt, state_of=state_of, movable=movable)
    except Exception as exc:  # noqa: BLE001 - tried again on the next look
        logger.warning("brief_challenge_not_checked message=%s error=%s: %s", message.id, type(exc).__name__, exc)
        store.save(message.id, PENDING if tried + 1 < MAX_ATTEMPTS else FAILED, attempts=tried + 1)
        return
    store.save(message.id, ANSWERED if reply.text else IGNORED, reply_to=brief.message_id, answer=reply.text)
