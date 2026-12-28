"""Channels a P2 names itself, beside P1's allowlist: an instance posts to the channel a person picked for it, which P1 may not read at all.

`PM_TEAMS_CHANNEL_IDS` holds them as `name=id` pairs, comma-separated. Such a channel runs on this P2's own settings (`PM_CHANNEL_TIMEZONE`,
`PM_CHANNEL_WORKING_DAYS`, `PM_CHANNEL_MORNING_AT`, `PM_CHANNEL_EVENING_AT`), never on P1's, even when P1 knows it too. With the setting empty there are none, and only P1's
list counts, as it always did.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import time

ENV_IDS = "PM_TEAMS_CHANNEL_IDS"
ENV_TIMEZONE = "PM_CHANNEL_TIMEZONE"
ENV_WORKING_DAYS = "PM_CHANNEL_WORKING_DAYS"
ENV_EVENING_AT = "PM_CHANNEL_EVENING_AT"
ENV_MORNING_AT = "PM_CHANNEL_MORNING_AT"
DEFAULT_TIMEZONE = "Asia/Colombo"
DEFAULT_WORKING_DAYS = "Mon,Tue,Wed,Thu,Fri"
DEFAULT_EVENING_AT = "17:45"
DEFAULT_MORNING_AT = "08:00"


def own_channels(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """{channel id: its name} for the channels this P2 names itself, in the order named."""
    env = os.environ if env is None else env
    found: dict[str, str] = {}
    for pair in (env.get(ENV_IDS) or "").split(","):
        name, _, channel_id = pair.partition("=")
        if name.strip() and channel_id.strip():
            found[channel_id.strip()] = name.strip()
    return found


def own_calendar(env: Mapping[str, str] | None = None) -> tuple[str, list[str], time]:
    """(timezone, working days, when the end-of-day summary goes) for the channels this P2 names itself."""
    env = os.environ if env is None else env
    days = [day.strip() for day in (env.get(ENV_WORKING_DAYS) or DEFAULT_WORKING_DAYS).split(",") if day.strip()]
    at = time.fromisoformat((env.get(ENV_EVENING_AT) or DEFAULT_EVENING_AT).strip())
    return (env.get(ENV_TIMEZONE) or DEFAULT_TIMEZONE).strip(), days, at


def own_morning_at(env: Mapping[str, str] | None = None) -> time:
    """When the morning brief goes to the channels this P2 names itself."""
    env = os.environ if env is None else env
    return time.fromisoformat((env.get(ENV_MORNING_AT) or DEFAULT_MORNING_AT).strip())
