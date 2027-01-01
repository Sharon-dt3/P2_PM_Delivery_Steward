-- Ticket changes asked for in chat (pm.chatchanges).
--   chat_changes        one row per message dealt with: what was answered, and whether the answer has gone
--   chat_change_watch   when each channel began to be watched: nothing said before it is ever acted on

CREATE TABLE IF NOT EXISTS chat_changes (
    channel_id  TEXT NOT NULL,
    message_id  TEXT NOT NULL,
    outcome     TEXT NOT NULL,              -- pending (the model has not answered) | ignored | answered | failed
    reply_to    TEXT,
    answer      TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    replied_at  TEXT,
    PRIMARY KEY (channel_id, message_id)
);

CREATE TABLE IF NOT EXISTS chat_change_watch (
    channel_id  TEXT PRIMARY KEY,
    since       TEXT NOT NULL
);
