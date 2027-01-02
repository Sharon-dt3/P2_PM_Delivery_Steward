"""When the channels are looked at for what people ask of this agent in them: ticket changes (pm.chatchanges, only where
PM_CHAT_CHANGE_PROJECTS names a project) and challenges to its briefs (pm.briefchallenges, on wherever the agent posts for
real; PM_BRIEF_CHALLENGES=0 turns them off). Every minute, in a thread of its own rather than as a scheduled job, so that a
look a minute leaves no run records."""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime
from pathlib import Path

from pm.adapters.item_links import link_items
from pm.adapters.teams import reply_in_thread
from pm.adapters.tracker_factory import get_tracker
from pm.briefchallenges.find import PostedBrief
from pm.briefchallenges.job import run_brief_challenge_tick
from pm.channel.summarizer import find_summarizer
from pm.channelbrief.identity import identify
from pm.channelbrief.tracker_section import tracker_name
from pm.chatchanges.job import run_chat_change_tick
from pm.jobs.channel_brief_job import run_channel_brief_job
from pm.risklog.runtime import follow_the_log
from pm.storage.db import DEFAULT_DB_PATH, init_db

logger = logging.getLogger("pm.chatchanges")

ENV_PROJECTS = "PM_CHAT_CHANGE_PROJECTS"
ENV_CHALLENGES = "PM_BRIEF_CHALLENGES"
LOOK_EVERY_SECONDS = 60


def enabled() -> bool:
    return bool(os.environ.get(ENV_PROJECTS, "").strip())


def posting_for_real() -> bool:
    return os.environ.get("TEAMS_PUBLISHER_MODE") == "power_automate"


def challenges_on() -> bool:
    return os.environ.get(ENV_CHALLENGES, "").strip() != "0" and posting_for_real()


def _rebuilder(config, name: str, db_path: str | Path):
    def rebuild(brief: PostedBrief, now: datetime) -> str | None:
        """The same brief made again now; nothing is proposed or posted by making it."""
        follow_the_log(db_path)
        made = run_channel_brief_job(
            config, name, brief.kind, moment=now, db_path=db_path, tracker=f"**From {tracker_name()}**" in brief.content, batches=False,
            dry_run=True,
        ).message
        # dressed as a posted brief is: ticket numbers linked, and the line saying which agent made it
        return None if made is None else identify(link_items(made, get_tracker(db_path=db_path)), config.publish_channel_id)

    return rebuild


def look(entries, *, db_path: str | Path, gateway) -> None:
    """Every channel once. `entries` is what add_channel_brief_jobs returned: (config, display name) per channel."""
    for config, name in entries:
        summarizer = find_summarizer(config.channel_id)
        if summarizer is None:
            continue
        try:
            tracker = get_tracker(db_path=db_path)
        except Exception as exc:  # noqa: BLE001 - said, and tried again in a minute
            logger.warning("chat_change_no_tracker error=%s: %s", type(exc).__name__, exc)
            return
        live = posting_for_real()
        if enabled():
            run_chat_change_tick(
                config.channel_id, db_path=db_path, tracker=tracker, database=summarizer.database, gateway=gateway,
                send_reply=reply_in_thread, live=live,
            )
        if challenges_on():  # after the changes: a message that moved a ticket is not answered a second time
            run_brief_challenge_tick(
                config.channel_id, db_path=db_path, tracker=tracker, database=summarizer.database, timezone_name=config.timezone,
                rebuild=_rebuilder(config, name, db_path), send_reply=reply_in_thread, live=live,
            )


def start(entries, *, db_path: str | Path = DEFAULT_DB_PATH, gateway=None, every: float = LOOK_EVERY_SECONDS) -> threading.Event | None:
    """Start looking; None when it is off. Set the event returned to stop."""
    if not entries or not (enabled() or challenges_on()):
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
