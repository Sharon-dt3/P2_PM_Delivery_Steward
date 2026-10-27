"""Which sprint is "the current one", chosen the same way everywhere.

One team has one sprint at a time, so this is never in doubt for it. A tracker that reads several projects (Jira: every project the account can browse) has several sprints running at
once, and the brief, the weekly report and the weekly report's own recomputation each used to pick a different one (the first match, the first match, the last match), so the report
disagreed with its own check and was refused. They all ask here now.

The rule: of the sprints whose dates include the day, the one with the MOST ITEMS; a tie goes to the one that started first, then to the lower id. The brief is about one sprint, so it uses this
choice and says when other sprints were also current. The weekly report is about every project, so it lists every current sprint (`current_sprints`), this one first.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

from pm.adapters.tracker import Sprint
from pm.state.snapshot import ProjectSnapshot


def current_sprints(snapshot: ProjectSnapshot, today: date) -> list[Sprint]:
    """Every sprint whose dates include the day, the one with the most items first, then by the same order (earlier start, then lower id)."""
    running = [s for s in snapshot.sprints if date.fromisoformat(s.start_date) <= today <= date.fromisoformat(s.end_date)]
    size = Counter(item.sprint_id for item in snapshot.items)
    return sorted(running, key=lambda s: (-size.get(s.id, 0), s.start_date, s.id))


def choose_current_sprint(snapshot: ProjectSnapshot, today: date) -> tuple[Sprint | None, bool]:
    """(the sprint, whether other sprints were also current that day). (None, False) when no sprint on file covers the day."""
    running = current_sprints(snapshot, today)
    if not running:
        return None, False
    return running[0], len(running) > 1
