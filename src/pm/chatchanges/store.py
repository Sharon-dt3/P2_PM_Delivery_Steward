from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pm.storage.db import get_connection

PENDING, IGNORED, ANSWERED, FAILED = "pending", "ignored", "answered", "failed"


@dataclass(frozen=True)
class Answer:
    message_id: str
    reply_to: str
    text: str
    attempts: int


class ChangeStore:
    TABLE, WATCH = "chat_changes", "chat_change_watch"

    def __init__(self, db_path: str | Path, channel_id: str) -> None:
        self._db, self._channel = db_path, channel_id

    def _run(self, sql: str, values: tuple) -> list:
        conn = get_connection(self._db)
        try:
            rows = conn.execute(sql, values).fetchall()
            conn.commit()
            return rows
        finally:
            conn.close()

    def watching_since(self, now: datetime) -> datetime:
        """When this channel began to be watched; `now` is recorded the first time."""
        self._run(f"INSERT OR IGNORE INTO {self.WATCH} (channel_id, since) VALUES (?, ?)", (self._channel, now.isoformat()))
        return datetime.fromisoformat(self._run(f"SELECT since FROM {self.WATCH} WHERE channel_id = ?", (self._channel,))[0][0])

    def dealt_with(self) -> dict[str, tuple[str, int]]:
        """message id -> (outcome, times tried)."""
        rows = self._run(f"SELECT message_id, outcome, attempts FROM {self.TABLE} WHERE channel_id = ?", (self._channel,))
        return {r[0]: (r[1], r[2]) for r in rows}

    def save(self, message_id: str, outcome: str, *, reply_to: str | None = None, answer: str | None = None, attempts: int = 0) -> None:
        self._run(
            f"INSERT OR REPLACE INTO {self.TABLE} (channel_id, message_id, outcome, reply_to, answer, attempts, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (self._channel, message_id, outcome, reply_to, answer, attempts, datetime.now(timezone.utc).isoformat()),
        )

    def unsent(self, limit: int) -> list[Answer]:
        rows = self._run(
            f"SELECT message_id, reply_to, answer, attempts FROM {self.TABLE} WHERE channel_id = ? AND outcome = ? AND replied_at IS NULL AND attempts < ?",
            (self._channel, ANSWERED, limit),
        )
        return [Answer(r[0], r[1], r[2], r[3]) for r in rows]

    def sent(self, message_id: str) -> None:
        self._run(f"UPDATE {self.TABLE} SET replied_at = ? WHERE channel_id = ? AND message_id = ?",
                  (datetime.now(timezone.utc).isoformat(), self._channel, message_id))

    def tried(self, message_id: str) -> None:
        self._run(f"UPDATE {self.TABLE} SET attempts = attempts + 1 WHERE channel_id = ? AND message_id = ?", (self._channel, message_id))


class BriefChallengeStore(ChangeStore):
    """The same record for challenges to a posted brief (pm.briefchallenges)."""

    TABLE, WATCH = "brief_challenges", "brief_challenge_watch"
