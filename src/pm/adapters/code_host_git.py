"""Code-host adapter over real git repositories on this machine, read-only (PM-04's interface, a real implementation).

Same narrow interface as CodeHostMock (pm.adapters.code_host): recent commits, one commit by sha, the state of `main`. Nothing past it knows git.
It only ever runs `git log`, `git rev-parse` and `git rev-list` (reads), against paths it is given, with no shell, a timeout, and git's own
prompts and optional lock files switched off. It never fetches, never writes, never needs a network.

A commit's `item_ref` is the first tracker item id its message names, as the tracker writes its ids (pm.item_keys): RSA-91 for Jira, PM-031 for the
seeded tracker. The plan's own row numbers (PM-29, two digits) are deliberately not item ids, so naming a plan row in a message is not a reference to work.
A message that names no such id has `item_ref = None`: a commit with no item reference. Whether the id names an item that really exists is
the caller's to check against the tracker; this adapter reports what the message says.

`author_id` is the author's name as git records it. It is not a roster id: matching authors to people is not guessed here.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from pm.adapters.code_host import (
    MAIN_REF,
    BranchNotFoundError,
    BranchState,
    CodeHost,
    Commit,
    CommitNotFoundError,
)
from pm.item_keys import SHAPE_ONLY, ItemKeys
from pm.state.moments import parse_moment

_FIELD, _RECORD = "\x1f", "\x1e"
_LOG_FORMAT = f"%H{_FIELD}%an{_FIELD}%cI{_FIELD}%B{_RECORD}"
_TIMEOUT_SECONDS = 20
_GITHUB = re.compile(r"^(?:https://(?:[^@/]+@)?github\.com/|(?:ssh://)?git@github\.com[:/])(?P<owner>[\w.-]+)/(?P<repo>[\w.-]+?)(?:\.git)?/?$")
_PREFERRED = ("dt3org", "origin")  # the organisation's copy first, then this person's own


class NotAGitRepository(Exception):
    """A configured path is not a git repository (or git could not read it)."""


def item_ref_of(message: str, keys: ItemKeys = SHAPE_ONLY) -> str | None:
    """The first tracker item id the message names, else None. `keys` are the tracker's own ids; without them any id-shaped text counts."""
    return keys.first(message, plan_rows_are_not_items=True)


class CodeHostGit(CodeHost):
    def __init__(self, repos: list[str | Path], item_keys: ItemKeys = SHAPE_ONLY, *, all_branches: bool = False) -> None:
        self._repos = [Path(r).expanduser() for r in repos]
        self._keys = item_keys
        # every local and remote-tracking branch (not the stash), rather than only the one checked out
        self._which = ["--branches", "--remotes"] if all_branches else []

    def _git(self, repo: Path, *args: str) -> str:
        env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
        try:
            done = subprocess.run(  # fixed read-only subcommands; the repo path is an argument, never a shell string
                ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True, timeout=_TIMEOUT_SECONDS, env=env,
            )
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
            raise NotAGitRepository(f"{repo}: {type(exc).__name__}") from exc
        return done.stdout

    def _commits_in(self, repo: Path) -> list[Commit]:
        raw = self._git(repo, "log", "--reverse", f"--format={_LOG_FORMAT}", *self._which)
        commits = []
        for record in raw.split(_RECORD):
            record = record.strip("\n")
            if not record:
                continue
            sha, author, committed_at, message = record.split(_FIELD, 3)
            message = message.strip()
            commits.append(Commit(sha=sha, author_id=author, message=message, item_ref=item_ref_of(message, self._keys), committed_at=committed_at))
        return commits

    def web_address(self, repo: str | Path) -> dict[str, str]:
        """Each GitHub remote of the repository and its web page, preferred first. A password in an address is never kept."""
        found = {}
        for name in self._git(Path(repo).expanduser(), "remote").split():
            url = self._git(Path(repo).expanduser(), "remote", "get-url", name).strip()
            match = _GITHUB.match(url)
            if match:
                found[name] = f"https://github.com/{match['owner']}/{match['repo']}"
        return dict(sorted(found.items(), key=lambda item: (_PREFERRED.index(item[0]) if item[0] in _PREFERRED else len(_PREFERRED), item[0])))

    def commit_url(self, repo: str | Path, sha: str, remotes: dict[str, str]) -> str | None:
        """The commit's page on the first remote that is known to hold it, or None: an unpushed commit has no page to link to."""
        for name, page in remotes.items():
            if self._git(Path(repo).expanduser(), "for-each-ref", "--count=1", f"--contains={sha}", f"refs/remotes/{name}").strip():
                return f"{page}/commit/{sha}"
        return None

    def list_commits(self, since: str | None = None) -> list[Commit]:
        commits = [c for repo in self._repos for c in self._commits_in(repo)]
        if since is not None:
            floor = parse_moment(since)
            commits = [c for c in commits if parse_moment(c.committed_at) >= floor]
        return sorted(commits, key=lambda c: (parse_moment(c.committed_at), c.sha))

    def get_commit(self, sha: str) -> Commit:
        for repo in self._repos:
            for commit in self._commits_in(repo):
                if commit.sha == sha or (len(sha) >= 7 and commit.sha.startswith(sha)):
                    return commit
        raise CommitNotFoundError(sha)

    def get_branch_state(self, ref: str) -> BranchState:
        """`main` of the first configured repository. With several repositories there is no single head, so only the first one answers."""
        if ref != MAIN_REF or not self._repos:
            raise BranchNotFoundError(ref)
        repo = self._repos[0]
        try:
            head = self._git(repo, "rev-parse", "--verify", MAIN_REF).strip()
            count = int(self._git(repo, "rev-list", "--count", MAIN_REF).strip())
        except NotAGitRepository as exc:
            raise BranchNotFoundError(ref) from exc
        return BranchState(ref=ref, head_sha=head, commit_count=count)
