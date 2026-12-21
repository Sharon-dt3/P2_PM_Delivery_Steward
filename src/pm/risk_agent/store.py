"""The agent's own record of what it judged: the one write path into risk_judgements (P2's database, written only by this agent)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from pm.commitments.store import ensure_current
from pm.risk_agent.judgement import Judgement
from pm.storage.db import DEFAULT_DB_PATH, get_connection


@dataclass(frozen=True)
class Costs:
    model: str
    prompt_version: str
    prompt_tokens: int
    completion_tokens: int
    cache_hit: bool


@dataclass(frozen=True)
class LastLook:
    judged_at: str
    seen: str
    status: str


class JudgementStore:
    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH) -> None:
        ensure_current(db_path)
        self._db_path = db_path

    def record(self, judgement: Judgement, *, now: datetime, seen: str, costs: Costs) -> None:
        conn = get_connection(self._db_path)
        try:
            conn.execute(
                """
                INSERT INTO risk_judgements (
                    risk_id, judged_at, seen, status, action, who_person_id, urgency, wording, evidence, confidence, why, note,
                    model, prompt_version, prompt_tokens, completion_tokens, cache_hit
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    judgement.risk_id, now.isoformat(), seen, judgement.status, judgement.action, judgement.who, judgement.urgency,
                    judgement.wording, json.dumps([{"fact_id": e.fact_id, "quote": e.quote} for e in judgement.evidence]),
                    judgement.confidence, judgement.why, judgement.note, costs.model, costs.prompt_version,
                    costs.prompt_tokens, costs.completion_tokens, int(costs.cache_hit),
                ),
            )
            conn.commit()
        finally:
            conn.close()

    def last_look(self, risk_id: str) -> LastLook | None:
        conn = get_connection(self._db_path)
        try:
            row = conn.execute(
                "SELECT judged_at, seen, status FROM risk_judgements WHERE risk_id = ? ORDER BY id DESC LIMIT 1", (risk_id,),
            ).fetchone()
        finally:
            conn.close()
        return None if row is None else LastLook(str(row[0]), str(row[1]), str(row[2]))

    def looks_since(self, since: datetime) -> int:
        """How many looks were made at or after `since` (the model calls the day's cap counts)."""
        conn = get_connection(self._db_path)
        try:
            return int(conn.execute("SELECT COUNT(*) FROM risk_judgements WHERE judged_at >= ?", (since.isoformat(),)).fetchone()[0])
        finally:
            conn.close()
