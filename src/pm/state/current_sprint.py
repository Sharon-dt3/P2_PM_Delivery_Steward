"""Which sprint is "the current one", chosen the same way everywhere.

One team has one sprint at a time, so this is never in doubt for it. A tracker that reads several projects (Jira: every project the account can browse) has several sprints running at
once, and the brief, the weekly report and the weekly report's own recomputation each used to pick a different one (the first match, the first match, the last match), so the report
disagreed with its own check and was refused. They all ask here now.

The rule: of the sprints whose dates include the day, the one with the MOST ITEMS; a tie goes to the one that started first, then to the lower id. It is arbitrary only in the sense that
a report about several teams cannot be about all of their sprints at once; it is the same answer every time, and a report says when other sprints were also current.
"""

from __future__ import annotations

from collections import Counter
from datetime import date

from pm.adapters.tracker import Sprint
from pm.state.snapshot import ProjectSnapshot


def choose_current_sprint(snapshot: ProjectSnapshot, today: date) -> tuple[Sprint | None, bool]:
    """(the sprint, whether other sprints were also current that day). (None, False) when no sprint on file covers the day."""
    running = [s for s in snapshot.sprints if date.fromisoformat(s.start_date) <= today <= date.fromisoformat(s.end_date)]
    if not running:
        return None, False
    size = Counter(item.sprint_id for item in snapshot.items)
    best = min(running, key=lambda s: (-size.get(s.id, 0), s.start_date, s.id))
    return best, len(running) > 1
