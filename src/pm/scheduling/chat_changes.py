"""When the channels are looked at for ticket changes asked for in them (pm.chatchanges): every minute, in a thread of its own rather
than as a scheduled job, so that a look a minute leaves no run records. Only where PM_CHAT_CHANGE_PROJECTS names a project."""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

from pm.adapters.teams import reply_in_thread
from pm.adapters.tracker_factory import get_tracker
from pm.channel.summarizer import find_summarizer
from pm.chatchanges.job import run_chat_change_tick
from pm.storage.db import DEFAULT_DB_PATH, init_db

logger = logging.getLogger("pm.chatchanges")

ENV_PROJECTS = "PM_CHAT_CHANGE_PROJECTS"
LOOK_EVERY_SECONDS = 60


def enabled() -> bool:
    return bool(os.environ.get(ENV_PROJECTS, "").strip())


def look(entries, *, db_path: str | Path, gateway) -> None:
    """Every channel once. `entries` is what add_channel_brief_jobs returned: (config, display name) per channel."""
    for config, _name in entries:
        summarizer = find_summarizer(config.channel_id)
        if summarizer is None:
            continue
        try:
            tracker = get_tracker(db_path=db_path)
        except Exception as exc:  # noqa: BLE001 - said, and tried again in a minute
            logger.warning("chat_change_no_tracker error=%s: %s", type(exc).__name__, exc)
            return
        run_chat_change_tick(
            config.channel_id, db_path=db_path, tracker=tracker, database=summarizer.database, gateway=gateway, send_reply=reply_in_thread,
            live=os.environ.get("TEAMS_PUBLISHER_MODE") == "power_automate",
        )


def start(entries, *, db_path: str | Path = DEFAULT_DB_PATH, gateway=None, every: float = LOOK_EVERY_SECONDS) -> threading.Event | None:
    """Start looking; None when it is off. Set the event returned to stop."""
    if not entries or not enabled():
        return None
    init_db(db_path)
    if gateway is None:
        from spine.llm.gateway import LLMGateway

        gateway = LLMGateway()
    stop = threading.Event()

    def watch() -> None:
        while not stop.wait(every):
            try:
                look(entries, db_path=db_path, gateway=gateway)
            except Exception as exc:  # noqa: BLE001 - the thread must outlive a bad minute
                logger.warning("chat_change_look_failed error=%s: %s", type(exc).__name__, exc)

    threading.Thread(target=watch, name="pm-chat-changes", daemon=True).start()
    return stop
