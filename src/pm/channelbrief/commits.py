"""The project's real git commits for a channel's brief: which commits were made on the day, and which of them name a tracker item.

Off unless PM_CHANNEL_REPOS says which repositories belong to a channel, e.g.
    PM_CHANNEL_REPOS="p1-agent-test=/path/to/P2_PM_Delivery_Steward,/path/to/P3_Agents;Teams-agent-test="
(channels split by `;`, a channel's repositories by `,`, the channel by its display name or id). A channel with none configured has no commit
sections at all. A repository may also be written "github:Owner/name", and is then fetched from GitHub first; PM_COMMIT_AUTHORS says whose commits are
listed, and under which member's name (pm.channelbrief.commit_history). Read-only, through pm.adapters.code_host_git; a repository that cannot be read leaves the sections out and says so in the audit,
and never takes the brief down.

A commit "names an item" when its message holds a tracker item id (PM-031). Whether that item exists is checked against the tracker: a commit that
names one the tracker does not have is shown as such, never as a link to work.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from zoneinfo import ZoneInfo

from pm.adapters.code_host_git import CodeHostGit, NotAGitRepository
from pm.adapters.tracker import ItemNotFoundError
from pm.adapters.tracker_factory import get_tracker
from pm.channelbrief.commit_history import people, readable
from pm.item_keys import item_keys_of
from pm.state.moments import parse_moment

logger = logging.getLogger(__name__)

ENV_REPOS = "PM_CHANNEL_REPOS"
ENV_PROJECT_REPOS = "PM_PROJECT_REPOS"  # a project's own agent: its repositories, whatever channel it posts to
ENV_AUTHORS = "PM_COMMIT_AUTHORS"


@dataclass(frozen=True)
class CommitLine:
    sha: str  # the first 7 characters, as git shows it
    subject: str  # the first line of the message, exactly as written
    author: str  # as git records it
    day: str  # the calendar date in the channel's timezone
    item_ref: str | None  # the tracker item id the message names, or None
    item_known: bool | None  # whether the tracker has that item; None when no item is named
    repo: str = ""  # the repository's name on GitHub, else its folder's
    url: str | None = None  # the commit's page on GitHub; None when it is not pushed anywhere with one


def repos_for(channel_name: str, channel_id: str) -> list[Path]:
    """The repositories configured for this channel (by display name, ignoring case, or by id), else the project's own; empty when neither."""
    raw = (os.environ.get(ENV_REPOS) or "").strip()
    for entry in filter(None, (part.strip() for part in raw.split(";"))):
        name, _, paths = entry.partition("=")
        if name.strip().lower() in (channel_name.lower(), channel_id.lower()):
            return [Path(p.strip()) for p in paths.split(",") if p.strip()]
    return [Path(p.strip()) for p in (os.environ.get(ENV_PROJECT_REPOS) or "").split(",") if p.strip()]


def commit_lines(repos: list[Path], *, day: date, timezone: str, db_path) -> tuple[tuple[CommitLine, ...], str]:
    """The commits made on `day` (the channel's calendar day), on any branch of these repositories, oldest first, and a word for the audit: ok |
    unreadable | stale (a GitHub repository could not be brought up to date)."""
    if not repos:
        return (), "off"
    tracker = get_tracker(db_path=db_path)
    zone = ZoneInfo(timezone)
    keys = item_keys_of(tracker)
    repos, stale = readable(repos)
    members = people(os.environ.get(ENV_AUTHORS))
    found, seen = [], set()
    try:
        for repo in repos:
            host = CodeHostGit([repo], keys, all_branches=True)
            today = [c for c in host.list_commits() if c.sha not in seen and parse_moment(c.committed_at).astimezone(zone).date() == day]
            seen.update(c.sha for c in today)  # one repository may be a copy of another: the first one named wins
            if members:
                today = [c for c in today if c.author_id.casefold() in members]
            if not today:
                continue
            remotes = host.web_address(repo)
            name = next(iter(remotes.values())).rsplit("/", 1)[-1] if remotes else Path(repo).expanduser().resolve().name
            for c in today:
                url = host.commit_url(repo, c.sha, remotes)
                found.append((c, url.split("/")[-3] if url else name, url))  # named as its link is
    except NotAGitRepository as exc:
        logger.warning("channel_brief_commits_unreadable error=%s", exc)
        return (), "unreadable"
    lines = []
    for c, repo_name, url in sorted(found, key=lambda each: (parse_moment(each[0].committed_at), each[0].sha)):
        known = None
        if c.item_ref:
            try:
                tracker.get_item(c.item_ref)
                known = True
            except ItemNotFoundError:
                known = False
        subject = c.message.splitlines()[0] if c.message else ""
        lines.append(CommitLine(c.sha[:7], subject, members.get(c.author_id.casefold(), c.author_id), day.isoformat(), c.item_ref, known, repo_name, url))
    return tuple(lines), "stale" if stale else "ok"
