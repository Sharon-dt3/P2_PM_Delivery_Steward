"""The tracker's part of a channel's morning brief: what the work items of the sprint running today say, and nothing else.

It is the morning brief of pm.reporting (facts in code, wording by the model, every line grounded), fed with the tracker alone. P2's own database holds the
seeded sample project's commits, promises and risks, and none of them may reach a real channel, so:

  read      work items, sprints and people, from the tracker PM_TRACKER names (Jira, Azure DevOps)
  not read  commits, chat messages, promises: a brief for a real channel has its own sources for those (pm.channelbrief.facts)
  risks     only an entry tied to one of the items shown; an entry with no item, or about another project, is left out

The brief is about work in hand, so it covers the items of the sprint(s) running on the day, plus anything blocked in the same projects. A tracker with
thousands of open items would otherwise make a message nobody reads. PM_MORNING_BRIEF_PROJECTS narrows it to named projects. With no sprint running there
is nothing to report, and it says so instead of listing everything.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from pm.adapters.risk_log import RiskLogMock
from pm.adapters.tracker_factory import get_tracker, tracker_kind
from pm.reporting.facts import compute_morning_brief_facts
from pm.reporting.morning_brief import generate_morning_brief
from pm.seed.build import CHANNEL_ID
from pm.state.snapshot import ProjectSnapshot, build_snapshot
from pm.storage.db import DEFAULT_DB_PATH

ENV_ENABLED = "PM_MORNING_FROM_TRACKER"
ENV_PROJECTS = "PM_MORNING_BRIEF_PROJECTS"
_TRACKER_NAMES = {"jira": "Jira", "azure_devops": "Azure DevOps", "mock": "the sample tracker"}


class NoTrackerBrief(Exception):
    """There is no tracker part to make. The message is fit to be said in a channel: no address, no error text."""


@dataclass(frozen=True)
class TrackerSection:
    tracker_name: str
    content: str
    lines: list[dict]  # the grounded lines, for the proposal's evidence
    dropped: dict[str, list[dict]]  # lines the model could not ground: a message with any waits for a person
    item_ids: tuple[str, ...]


class _NotRead:
    """The sources a tracker-only snapshot leaves empty (see the module docstring)."""

    def list_commits(self, since: str | None = None) -> list:
        return []

    def list_commitments(self, member_id: str | None = None) -> list:
        return []

    def list_messages(self, channel_id: str, *args, **kwargs) -> SimpleNamespace:
        return SimpleNamespace(messages=[])


def tracker_name() -> str:
    return _TRACKER_NAMES.get(tracker_kind(), tracker_kind())


def configured_projects() -> frozenset[str]:
    """The project keys of PM_MORNING_BRIEF_PROJECTS (VIZ, BA ...); empty means every project with a sprint running."""
    return frozenset(part.strip().upper() for part in os.environ.get(ENV_PROJECTS, "").split(",") if part.strip())


def _project(item_id: str) -> str:
    return item_id.rsplit("-", 1)[0].upper()


def in_hand(snapshot: ProjectSnapshot, projects: frozenset[str]) -> ProjectSnapshot:
    """The snapshot cut down to the work in hand on its own day. Raises NoTrackerBrief when no sprint of the wanted projects is running."""
    day = datetime.fromisoformat(snapshot.taken_at).astimezone(ZoneInfo(snapshot.timezone)).date().isoformat()
    running = {sprint.id for sprint in snapshot.sprints if sprint.start_date <= day <= sprint.end_date}
    wanted = [item for item in snapshot.items if not projects or _project(item.id) in projects]
    in_sprint = [item for item in wanted if item.sprint_id in running]
    if not in_sprint:
        where = f" in {', '.join(sorted(projects))}" if projects else ""
        raise NoTrackerBrief(f"no sprint is running on {day}{where}")

    keys = {_project(item.id) for item in in_sprint}
    items = in_sprint + [item for item in wanted if item.status == "blocked" and item.sprint_id not in running and _project(item.id) in keys]
    shown = {item.id for item in items}
    sprint_ids = {item.sprint_id for item in in_sprint}
    owners = {item.assignee_id for item in items}
    return snapshot.model_copy(update={
        "items": items,
        "sprints": [sprint for sprint in snapshot.sprints if sprint.id in sprint_ids],
        "roster": [person for person in snapshot.roster if person.id in owners],
        "risks": [risk for risk in snapshot.risks if risk.related_item_id in shown],
    })


def tracker_snapshot(moment: datetime, timezone_name: str, *, db_path: str | Path = DEFAULT_DB_PATH, projects: frozenset[str] = frozenset()) -> ProjectSnapshot:
    """The work in hand as it stood at `moment`. Nothing is stored."""
    not_read = _NotRead()
    snapshot = build_snapshot(
        get_tracker(db_path=db_path), not_read, not_read, CHANNEL_ID, risk_log=RiskLogMock(db_path=db_path), commitments_store=not_read,
        taken_at=moment.isoformat(), tz_name=timezone_name,
    )
    return in_hand(snapshot, projects)


def tracker_section(moment: datetime, timezone_name: str, gateway, *, db_path: str | Path = DEFAULT_DB_PATH) -> TrackerSection:
    """Raises NoTrackerBrief when there is nothing to report or the tracker cannot be read."""
    name = tracker_name()
    try:
        snapshot = tracker_snapshot(moment, timezone_name, db_path=db_path, projects=configured_projects())
    except NoTrackerBrief:
        raise
    except Exception as exc:  # the reason goes to the log through the chained exception, never into a channel
        raise NoTrackerBrief(f"{name} could not be read") from exc

    facts = compute_morning_brief_facts(snapshot).model_copy(update={"reads_commitments": False})
    brief = generate_morning_brief(facts, gateway)
    lines = [
        {"section": f"tracker:{section}", "reference_id": line.message_id, "text": line.text, "quote": line.quote}
        for section, grounded in brief.sections.items()
        for line in grounded
    ]
    return TrackerSection(name, brief.content, lines, brief.dropped, tuple(item.id for item in snapshot.items))
