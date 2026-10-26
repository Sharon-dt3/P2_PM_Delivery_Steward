"""Which tracker P2 reads from. One setting, PM_TRACKER, decides:

  mock   (the default)  TrackerMock over P2's own seeded database. Nothing about a run changes.
  jira                  JiraTracker over a real Jira Cloud project, READ-ONLY (pm.adapters.jira_tracker). Needs JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN
                        and PM_JIRA_PROJECTS in .env. Writes to the tracker (an approved proposal that would create, move or comment on an item) are refused,
                        and nothing in Jira changes.

Every place that reads the tracker asks here instead of building TrackerMock itself, so switching is one setting and no caller needs to know. The Jira
tracker is built once per process, so its short cache is shared and Jira is not asked for the same thing by every job.
"""

from __future__ import annotations

import os
from pathlib import Path

from pm.adapters.jira_tracker import JiraTracker, JiraTrackerSettings
from pm.adapters.tracker import Tracker, TrackerMock
from pm.storage.db import DEFAULT_DB_PATH

_jira: JiraTracker | None = None


def tracker_kind() -> str:
    kind = os.environ.get("PM_TRACKER", "mock").strip().lower() or "mock"
    if kind not in ("mock", "jira"):
        raise ValueError(f"PM_TRACKER must be mock or jira, got {kind!r}")
    return kind


def get_tracker(db_path: str | Path = DEFAULT_DB_PATH) -> Tracker:
    """The tracker P2 reads. `db_path` is P2's own database, used by the mock; the Jira tracker does not use it."""
    global _jira
    if tracker_kind() == "jira":
        if _jira is None:
            _jira = JiraTracker(JiraTrackerSettings.from_env())
        return _jira
    return TrackerMock(db_path=db_path)


def reset_tracker_cache() -> None:
    """Forget the Jira tracker built so far, so the next get_tracker() reads the environment again. For tests and for a long-running process whose settings changed."""
    global _jira
    _jira = None
