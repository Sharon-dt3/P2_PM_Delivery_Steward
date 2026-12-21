-- 0009_risk_judgements.sql
-- The risk follow-up agent's own record of what it judged about each open risk-log entry (observe-only to begin with).
-- Written only by the agent (pm.risk_agent.store). No foreign keys: a risk can be about an item of any tracker, as in 0008.

CREATE TABLE IF NOT EXISTS risk_judgements (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    risk_id           TEXT NOT NULL,
    judged_at         TEXT NOT NULL,         -- UTC, ISO 8601
    seen              TEXT NOT NULL,         -- fingerprint of the facts the model was shown (a change means a new look)
    status            TEXT NOT NULL,         -- open | resolved | not_a_risk
    action            TEXT NOT NULL,         -- none | wait | nudge | escalate
    who_person_id     TEXT,                  -- who the nudge or escalation would go to
    urgency           TEXT NOT NULL,
    wording           TEXT NOT NULL DEFAULT '',
    evidence          TEXT NOT NULL DEFAULT '[]',   -- JSON [{fact_id, quote}], checked in code
    confidence        REAL,
    why               TEXT NOT NULL DEFAULT '',
    note              TEXT NOT NULL DEFAULT '',     -- what the checks in code changed, if anything
    model             TEXT,
    prompt_version    TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    cache_hit         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_risk_judgements_risk ON risk_judgements (risk_id, id);
