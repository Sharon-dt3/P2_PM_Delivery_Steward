"""The channel's messages, read (never written) from the database of the work summariser that reads the channel."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pm.risk_agent.situation import plain_text

_SELECT = (
    "SELECT m.id, m.channel_id, m.author_id, m.posted_at, m.thread_root_id, m.body_raw, m.is_bot, p.display_name, p.email "
    "FROM messages m LEFT JOIN members p ON p.id = m.author_id "
    "WHERE m.channel_id = ? AND m.is_deleted = 0 AND m.is_system = 0"
)


@dataclass(frozen=True)
class ChatMessage:
    id: str
    channel_id: str
    author_id: str | None
    author_name: str | None
    author_email: str | None
    posted_at: datetime
    root_id: str | None
    text: str
    is_bot: bool


def _message(row) -> ChatMessage:
    ident, channel, author, posted, root, body, is_bot, name, email = row
    return ChatMessage(
        id=ident, channel_id=channel, author_id=author, author_name=name, author_email=email,
        posted_at=datetime.fromisoformat(str(posted).replace("Z", "+00:00")), root_id=root, text=plain_text(body or ""), is_bot=bool(is_bot),
    )


def read_channel(database: str | Path, channel_id: str) -> list[ChatMessage]:
    """The channel's messages, oldest first; empty when the summariser has no database yet."""
    if not Path(database).is_file():
        return []
    conn = sqlite3.connect(f"file:{Path(database).resolve()}?mode=ro", uri=True, timeout=30)
    try:
        rows = conn.execute(_SELECT, (channel_id,)).fetchall()
    finally:
        conn.close()
    return sorted((_message(row) for row in rows), key=lambda m: (m.posted_at, m.id))


def thread_before(messages: list[ChatMessage], message: ChatMessage) -> str:
    """What was said earlier in the thread this message replies to; empty for a message that starts one."""
    if not message.root_id:
        return ""
    earlier = [m for m in messages if (m.id == message.root_id or m.root_id == message.root_id) and m.posted_at < message.posted_at]
    return "\n".join(m.text for m in earlier)
