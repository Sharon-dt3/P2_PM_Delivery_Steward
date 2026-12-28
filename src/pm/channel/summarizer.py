"""What a project's own agent reads of its channel: the records of the work summariser (P1) that reads it (ADR-048).

An agent reads no Teams channel itself. P1 writes one record per channel per day, and a project's agent (pm.instance) has that record only where a
summariser keeps one for its channel, found by the channel's id: a summariser DEB added keeps its records and messages in P1's `instances/<id>/`; the
first channels keep theirs in P1's own `outcomes/` and `data/p1_live.db`. It is looked for on every run, so a summariser added later is read from the
next brief with no restart. With none, the agent reports from the tracker alone.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import dotenv_values

from pm.adapters.teams import P1_REPO_ROOT

ENV_FOLLOW = "PM_FOLLOW_SUMMARIZER"  # "1" for a project's own agent: the chat is read only where a summariser keeps it
ENV_INSTANCE_FOLDER = "PM_INSTANCE_FOLDER"  # the project's own folder, so its channel can be compared with the other projects'

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Summarizer:
    outcomes: Path
    database: Path


def follows(env: Mapping[str, str] | None = None) -> bool:
    return (os.environ if env is None else env).get(ENV_FOLLOW) == "1"


def _reads(channel_file: Path, channel_id: str) -> bool:
    try:
        held = yaml.safe_load(channel_file.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        log.warning("a channel file could not be read: %s", channel_file)
        return False
    return isinstance(held, dict) and held.get("channel_id") == channel_id


def find_summarizer(channel_id: str, root: Path | None = None) -> Summarizer | None:
    """Where the records of the summariser reading this channel are kept, or None when no summariser reads it."""
    root = P1_REPO_ROOT if root is None else root
    for channel_file in sorted(root.glob("instances/channel-*/channels/*.yaml")):
        if _reads(channel_file, channel_id):
            folder = channel_file.parents[1]
            return Summarizer(folder / "outcomes", folder / "p1.db")
    if any(_reads(channel_file, channel_id) for channel_file in sorted((root / "config" / "channels").glob("*.yaml"))):
        return Summarizer(root / "outcomes", root / "data" / "p1_live.db")
    return None


def shared_with_another_project(channel_id: str, env: Mapping[str, str] | None = None) -> bool:
    """Whether another project's agent posts to this channel too: what is said there then cannot be taken to be about this project unless it names one
    of its items. False for an agent that is not a project's own."""
    named = (os.environ if env is None else env).get(ENV_INSTANCE_FOLDER, "")
    if not named:
        return False
    own = Path(named)
    for settings in own.parent.glob("*/.env"):
        if settings.parent.name == own.name:
            continue
        pairs = (dotenv_values(settings, interpolate=False).get("PM_TEAMS_CHANNEL_IDS") or "").split(",")
        if any(pair.partition("=")[2].strip() == channel_id for pair in pairs):
            return True
    return False
