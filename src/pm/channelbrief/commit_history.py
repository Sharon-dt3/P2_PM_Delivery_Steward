"""
Commit history read from GitHub, and whose commits a channel lists.

A repository entry written "github:Owner/name" is read from a copy this module keeps up to date: commit history only, no file contents, fetched with
this machine's own git sign-in. It never asks for a password and never pushes. Any other entry is a folder, read as it stands.

Whose commits are listed is set as "Member Name=git name|another git name;Other Member=...": with it, only those people's commits are listed, each
under the member's name; without it, every commit is, under the name git records.

P1's daily digest has its own copy of this (p1.reporting.commit_history); this one is P2's, so that P2 does not need that file in P1's repository.
"""

from __future__ import annotations

import fcntl
import logging
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

logger = logging.getLogger(__name__)

PREFIX = "github:"
ENV_HISTORY_DIR = "COMMIT_HISTORY_DIR"
_NAME = re.compile(r"^[\w.-]+/[\w.-]+$")
_FETCHED = "last_fetched"  # touched only after a fetch that succeeded
_FRESH_SECONDS = 300  # two agents, or one brief after another, do not fetch the same repository again within this
_TIMEOUT_SECONDS = 30


def history_dir() -> Path:
    return Path(os.environ.get(ENV_HISTORY_DIR) or Path(__file__).resolve().parents[3] / "data" / "commit_history").expanduser()


def readable(entries: list[Path]) -> tuple[list[Path], list[str]]:
    """The folders to read for these entries, and the names of the GitHub repositories that could not be brought up to date (one fetched before is
    still read as it was; one never fetched is left out)."""
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(_one, entries))
    return [folder for folder, _ in results if folder is not None], [name for _, name in results if name is not None]


def _one(entry: Path) -> tuple[Path | None, str | None]:
    text = str(entry)
    if not text.startswith(PREFIX):
        return entry, None
    name = text[len(PREFIX):]
    if not _NAME.match(name):
        logger.warning("commit_history_bad_entry entry=%s", text)
        return None, name
    folder = history_dir() / name.replace("/", "__")
    try:
        folder.parent.mkdir(parents=True, exist_ok=True)
        with open(f"{folder}.lock", "w", encoding="utf-8") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if not _fresh(folder):
                _fetch(folder, name)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("commit_history_not_fetched repo=%s error=%s", name, type(exc).__name__)
        return (folder if (folder / _FETCHED).exists() else None), name
    return folder, None


def _fresh(folder: Path) -> bool:
    marker = folder / _FETCHED
    return marker.exists() and time.time() - marker.stat().st_mtime < _FRESH_SECONDS


def _git(*args: str) -> None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}
    subprocess.run(["git", *args], check=True, capture_output=True, timeout=_TIMEOUT_SECONDS, env=env)  # never a shell string


def _fetch(folder: Path, name: str) -> None:
    if not (folder / "config").exists():
        _git("init", "-q", "--bare", str(folder))
    for key, value in (("url", f"https://github.com/{name}.git"), ("fetch", "+refs/heads/*:refs/remotes/origin/*"),
                       ("promisor", "true"), ("partialclonefilter", "tree:0")):
        _git("-C", str(folder), "config", f"remote.origin.{key}", value)
    _git("-C", str(folder), "fetch", "--quiet", "--prune", "--no-tags", "--filter=tree:0", "origin")
    (folder / _FETCHED).touch()


def people(raw: str | None) -> dict[str, str]:
    """Each git name (ignoring case) and the member it stands for; empty when nobody is set."""
    found = {}
    for entry in filter(None, (part.strip() for part in (raw or "").split(";"))):
        member, _, names = entry.partition("=")
        for git_name in names.split("|"):
            if member.strip() and git_name.strip():
                found[git_name.strip().casefold()] = member.strip()
    return found
