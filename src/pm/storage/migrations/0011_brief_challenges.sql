-- Challenges to a posted morning brief or end-of-day summary (pm.briefchallenges), kept like ticket changes asked for in chat.
--   brief_challenges        one row per challenge: what was answered, and whether the answer has gone
--   brief_challenge_watch   when each channel began to be watched: nothing said before it is ever answered

CREATE TABLE IF NOT EXISTS brief_challenges (
    channel_id  TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    outcome     TEXT NOT NULL,              -- pending (could not be checked yet) | ignored | answered | failed
    reply_to    TEXT,
    answer      TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    replied_at  TEXT,
    PRIMARY KEY (channel_id, message_id)
);

CREATE TABLE IF NOT EXISTS brief_challenge_watch (
    channel_id  TEXT PRIMARY KEY,
    since       TEXT NOT NULL
);
