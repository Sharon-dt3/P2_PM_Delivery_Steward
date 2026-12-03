"""Which tracker P2 reads from. One setting, PM_TRACKER, decides:

  mock   (the default)  TrackerMock over P2's own seeded database. Nothing about a run changes.
  jira                  JiraTracker over a real Jira Cloud project, READ-ONLY (pm.adapters.jira_tracker). Needs JIRA_BASE_URL, JIRA_EMAIL, JIRA_API_TOKEN
                        and PM_JIRA_PROJECTS in .env. Writes to the tracker (an approved proposal that would create, move or comment on an item) are refused,
                        and nothing in Jira changes.
  azure_devops          AzureDevOpsTracker over Azure DevOps Services, READ-ONLY (pm.adapters.azure_devops_tracker). Needs AZURE_DEVOPS_ORG_URL,
                        AZURE_DEVOPS_PAT (the read-only token) and AZURE_DEVOPS_PROJECT in .env, and a mapping file per project in config/azure_devops/. Writes are refused here too.

Every place that reads the tracker asks here instead of building TrackerMock itself, so switching is one setting and no caller needs to know. A real tracker is
built once per process, so its short cache is shared and the tracker is not asked for the same thing by every job.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from pm.adapters.azure_devops_mapping import AzureDevOpsTrackerSettings
from pm.adapters.azure_devops_tracker import AzureDevOpsTracker
from pm.adapters.jira_tracker import JiraTracker, JiraTrackerSettings
from pm.adapters.tracker import Tracker, TrackerMock
from pm.storage.db import DEFAULT_DB_PATH

_REAL: dict[str, Callable[[], Tracker]] = {
    "jira": lambda: JiraTracker(JiraTrackerSettings.from_env()),
    "azure_devops": lambda: AzureDevOpsTracker(AzureDevOpsTrackerSettings.from_env()),
}
_built: dict[str, Tracker] = {}


def tracker_kind() -> str:
    kind = os.environ.get("PM_TRACKER", "mock").strip().lower() or "mock"
    if kind != "mock" and kind not in _REAL:
        raise ValueError(f"PM_TRACKER must be mock, jira or azure_devops, got {kind!r}")
    return kind


def get_tracker(db_path: str | Path = DEFAULT_DB_PATH) -> Tracker:
    """The tracker P2 reads. `db_path` is P2's own database, used by the mock; a real tracker does not use it."""
    kind = tracker_kind()
    if kind == "mock":
        return TrackerMock(db_path=db_path)
    if kind not in _built:
        _built[kind] = _REAL[kind]()
    return _built[kind]


def reset_tracker_cache() -> None:
    """Forget the real tracker built so far, so the next get_tracker() reads the environment again. For tests and for a long-running process whose settings changed."""
    _built.clear()
