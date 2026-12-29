"""The tracker's part of a channel's morning brief and end-of-day summary: what the work items of the sprint running today say, and nothing else. The
morning one says where the work stands; the evening one says what changed since the morning, by the same comparison as the tracker delta (pm.state.diff).

The facts are the morning brief's own (pm.reporting.facts), fed with the tracker alone and written by code in the chat brief's own style (pm.channelbrief
.tracker_render). P2's own database holds the seeded sample project's commits, promises and risks, and none of them may reach a real channel, so:

  read      work items, sprints and people, from the tracker PM_TRACKER names (Jira, Azure DevOps)
  not read  commits, chat messages, promises: a brief for a real channel has its own sources for those (pm.channelbrief.facts)
  risks     an entry tied to a ticket the tracker holds, whichever sprint it is in (so a standing risk does not vanish when its sprint is not the one running);
            an entry with no ticket, a ticket the tracker does not have, or (when projects are named) another project's ticket, is left out

The brief is about work in hand, so it covers the items of the sprint(s) running on the day, plus anything blocked in the same projects. A tracker with
thousands of open items would otherwise make a message nobody reads. PM_MORNING_BRIEF_PROJECTS narrows it to named projects. With no sprint running there
is nothing to report, and it says so instead of listing everything.

Across several projects (Jira: every project the account can browse) a sprint is not the measure, because most may have none running: work in hand is
then also whatever is blocked, under way or just finished, and the morning brief is written project by project (pm.channelbrief.by_project).
"""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from pm.adapters.risk_log import RiskLogMock
from pm.adapters.tracker_factory import get_tracker, tracker_kind
from pm.channelbrief.by_project import in_view, render_by_project, spans_projects
from pm.channelbrief.last_seen import LastSeen, Seen
from pm.channelbrief.tracker_render import (
    Ticket,
    change_evidence_lines,
    entry_lines,
    evidence_lines,
    render_tracker_changes,
    render_tracker_facts,
)
from pm.reporting.end_of_day_facts import compute_end_of_day_facts
from pm.reporting.facts import compute_morning_brief_facts
from pm.seed.build import CHANNEL_ID
from pm.state.diff import compute_delta
from pm.state.moments import parse_moment
from pm.state.snapshot import UNMAPPED, NotRead, ProjectSnapshot, build_snapshot
from pm.storage.db import DEFAULT_DB_PATH

ENV_ENABLED = "PM_MORNING_FROM_TRACKER"
ENV_EVENING_ENABLED = "PM_EVENING_FROM_TRACKER"
ENV_PROJECTS = "PM_MORNING_BRIEF_PROJECTS"
ENV_WITHOUT_SPRINT = "PM_BRIEF_WITHOUT_SPRINT"  # "1": one project with no sprint running still has a brief, of what is blocked, under way or just done
_TRACKER_NAMES = {"jira": "Jira", "azure_devops": "Azure DevOps", "mock": "the sample tracker"}


class NoTrackerBrief(Exception):
    """There is no tracker part to make. The message is fit to be said in a channel: no address, no error text."""


@dataclass(frozen=True)
class TrackerSection:
    tracker_name: str
    content: str
    lines: list[dict]  # what each line rests on, for the proposal's evidence
    item_ids: tuple[str, ...]
    has_news: bool = True  # False for an evening on which nothing in the work changed
    keep: Callable[[], None] | None = None  # keeps the tickets this summary saw, for the next one to compare with


def tracker_name() -> str:
    return _TRACKER_NAMES.get(tracker_kind(), tracker_kind())


def configured_projects() -> frozenset[str]:
    """The project keys of PM_MORNING_BRIEF_PROJECTS (VIZ, BA ...); empty means every project with a sprint running."""
    return frozenset(part.strip().upper() for part in os.environ.get(ENV_PROJECTS, "").split(",") if part.strip())


def _project(item_id: str) -> str:
    return item_id.rsplit("-", 1)[0].upper()


def _is_about_a_ticket_in_view(risk, known: set[str], projects: frozenset[str]) -> bool:
    """A risk is shown when it names a ticket the tracker really holds (and, when projects are named, one of theirs). Whether it is shown does not
    depend on which sprint is running: the risk log is a standing record, and a risk on a ticket outside today's sprint is still open. One with no
    ticket, or a ticket this tracker has never heard of (the sample project's, on a real tracker), is left out."""
    ticket = risk.related_item_id
    return bool(ticket) and ticket in known and (not projects or _project(ticket) in projects)


def _day(snapshot: ProjectSnapshot):
    return datetime.fromisoformat(snapshot.taken_at).astimezone(ZoneInfo(snapshot.timezone)).date()


def _wanted(snapshot: ProjectSnapshot, projects: frozenset[str]) -> list:
    return [item for item in snapshot.items if not projects or _project(item.id) in projects]


def in_hand(snapshot: ProjectSnapshot, projects: frozenset[str]) -> ProjectSnapshot:
    """The snapshot cut down to the work in hand on its own day. Raises NoTrackerBrief when there is none: within one project, when no sprint is running
    (unless PM_BRIEF_WITHOUT_SPRINT says to report what is blocked, under way or just done instead)."""
    today = _day(snapshot)
    day = today.isoformat()
    running = {sprint.id for sprint in snapshot.sprints if sprint.start_date <= day <= sprint.end_date}
    wanted = _wanted(snapshot, projects)
    where = f" in {', '.join(sorted(projects))}" if projects else ""
    sprintless = os.environ.get(ENV_WITHOUT_SPRINT) == "1" and not any(item.sprint_id in running for item in wanted)
    if spans_projects(wanted) or sprintless:
        items = [item for item in wanted if in_view(item, today, running)]
        if not items:
            raise NoTrackerBrief(f"nothing is in hand on {day}{where}")
    else:
        in_sprint = [item for item in wanted if item.sprint_id in running]
        if not in_sprint:
            raise NoTrackerBrief(f"no sprint is running on {day}{where}")
        keys = {_project(item.id) for item in in_sprint}
        items = in_sprint + [item for item in wanted if item.status == "blocked" and item.sprint_id not in running and _project(item.id) in keys]
    known = {item.id for item in snapshot.items}  # every ticket the tracker holds, not only those in a sprint running today
    sprint_ids = {item.sprint_id for item in items if item.sprint_id in running}
    owners = {item.assignee_id for item in items}
    return snapshot.model_copy(update={
        "items": items,
        "sprints": [sprint for sprint in snapshot.sprints if sprint.id in sprint_ids],
        "roster": [person for person in snapshot.roster if person.id in owners],
        "risks": [risk for risk in snapshot.risks if _is_about_a_ticket_in_view(risk, known, projects)],
    })


def _snapshot(moment: datetime, timezone_name: str, db_path) -> ProjectSnapshot:
    """Everything the tracker holds as it stood at `moment`, and nothing from P2's own database but the risk log. Nothing is stored."""
    not_read = NotRead()
    return build_snapshot(
        get_tracker(db_path=db_path), not_read, not_read, CHANNEL_ID, risk_log=RiskLogMock(db_path=db_path), commitments_store=not_read,
        taken_at=moment.isoformat(), tz_name=timezone_name,
    )


def tracker_snapshot(moment: datetime, timezone_name: str, *, db_path: str | Path = DEFAULT_DB_PATH, projects: frozenset[str] = frozenset()) -> ProjectSnapshot:
    """The work in hand as it stood at `moment`."""
    return in_hand(_snapshot(moment, timezone_name, db_path), projects)


def _delivered_by_nobody(snapshot: ProjectSnapshot, since: str | None) -> tuple[tuple[str, str], ...]:
    """Finished items with no assignee, by the facts' own rule for "delivered". Without them the Delivered count disagrees with the sprint's."""
    return tuple(sorted(
        (item.id, item.title) for item in snapshot.items
        if item.assignee_id is None and item.status == "done" and (since is None or item.done_at is None or item.done_at >= since)
    ))


def _reading(make) -> TrackerSection:
    """`make(tracker name)` builds a section. Anything that stops it becomes NoTrackerBrief, whose words are fit for a channel."""
    name = tracker_name()
    try:
        return make(name)
    except NoTrackerBrief:
        raise
    except Exception as exc:  # the reason goes to the log through the chained exception, never into a channel
        raise NoTrackerBrief(f"{name} could not be read") from exc


def tracker_section(moment: datetime, timezone_name: str, *, db_path: str | Path = DEFAULT_DB_PATH) -> TrackerSection:
    """Where the work stands, for a morning brief. Raises NoTrackerBrief when there is nothing to report or the tracker cannot be read."""
    def make(name: str) -> TrackerSection:
        projects = configured_projects()
        everything = _snapshot(moment, timezone_name, db_path)
        snapshot = in_hand(everything, projects)
        facts = compute_morning_brief_facts(snapshot)
        item_ids = tuple(item.id for item in snapshot.items)
        wanted = _wanted(everything, projects)
        if spans_projects(wanted):
            risks = [Ticket(b.risk_id, b.title, f"{b.severity}, {b.related_item_id}" if b.related_item_id else b.severity) for b in facts.blockers]
            content, found = render_by_project(everything.model_copy(update={"items": wanted}), _day(everything), risks, name)
            return TrackerSection(name, content, entry_lines(found), item_ids)
        done = _delivered_by_nobody(snapshot, facts.delivered_since)
        return TrackerSection(
            name, render_tracker_facts(facts, name, delivered_by_nobody=done), evidence_lines(facts, delivered_by_nobody=done),
            item_ids,
        )

    return _reading(make)


def _since_this_morning(evening: ProjectSnapshot, projects: frozenset[str], morning_moment: datetime, timezone_name: str, db_path):
    """The morning rebuilt from the tracker's own history, and the work in hand then or now."""
    morning = _snapshot(morning_moment, timezone_name, db_path)
    # what was in hand this morning counts too: a ticket unblocked and closed today would otherwise drop out of the comparison
    wanted = {item.id for item in in_hand(evening, projects).items}
    try:
        wanted |= {item.id for item in in_hand(morning, projects).items}
    except NoTrackerBrief:
        pass  # no sprint was running at this morning's time: the day compares what is in hand now
    before, after = (
        snapshot.model_copy(update={"items": [item for item in snapshot.items if item.id in wanted]}) for snapshot in (morning, evening)
    )
    return before, after


def _since_the_last_summary(seen: Seen, evening: ProjectSnapshot, projects: frozenset[str], name: str):
    """Every ticket as it was seen then, against every ticket now: the only way to show one that has since gone."""
    then = evening.model_copy(update={"items": seen.items, "taken_at": seen.at})
    before, after = (snapshot.model_copy(update={"items": _wanted(snapshot, projects)}) for snapshot in (then, evening))
    if before.items and not after.items:  # a read that came back empty is a fault, not every ticket removed
        raise NoTrackerBrief(f"{name} returned no tickets")
    return before, after


def tracker_changes_section(
    moment: datetime, timezone_name: str, *, since: time, db_path: str | Path = DEFAULT_DB_PATH, channel_id: str | None = None,
) -> TrackerSection:
    """What changed in the work since the channel's last end-of-day summary, as it was seen then (pm.channelbrief.last_seen). The first time, or with
    no channel named, it is what changed in the work in hand since `since` that day (the channel's morning), rebuilt from the tracker's own history.
    Raises NoTrackerBrief like tracker_section."""
    def make(name: str) -> TrackerSection:
        projects = configured_projects()
        zone = ZoneInfo(timezone_name)
        day = moment.astimezone(zone).date()
        evening = _snapshot(moment, timezone_name, db_path)
        kept = LastSeen(db_path, channel_id, tracker_kind()) if channel_id else None
        seen = kept.before(day.isoformat()) if kept else None
        try:
            now_in_hand = in_hand(evening, projects)
        except NoTrackerBrief:
            if seen is None:
                raise
            now_in_hand = evening.model_copy(update={"items": [], "sprints": []})  # nothing in hand, but something may still have gone
        if seen is None:
            morning_moment = datetime.combine(day, since, tzinfo=zone)
            before, after = _since_this_morning(evening, projects, morning_moment, timezone_name, db_path)
            since_words = since.strftime("%H:%M")
        else:
            before, after = _since_the_last_summary(seen, evening, projects, name)
            since_words = f"the last summary ({parse_moment(seen.at).astimezone(zone):%d %b %H:%M})"
        delta = compute_delta(before, after, get_tracker(db_path=db_path))
        facts = compute_end_of_day_facts(delta, before, after, morning_source="reconstructed" if seen is None else "stored")
        if seen is not None:  # "other open items" means the work in hand, not every ticket that was compared
            changed = set(facts.changed_ids)
            unchanged = sum(1 for item in now_in_hand.items if item.status not in ("done", UNMAPPED) and item.id not in changed)
            facts = facts.model_copy(update={"unchanged_open_count": unchanged})
        sprint = compute_morning_brief_facts(now_in_hand).sprint if now_in_hand.items else None
        scope = "Across all projects." if spans_projects(_wanted(evening, projects)) else None
        keep = None if kept is None else lambda: kept.keep(day.isoformat(), moment.isoformat(), evening.items)
        return TrackerSection(
            name, render_tracker_changes(facts, sprint, name, since=since_words, scope=scope), change_evidence_lines(facts),
            tuple(facts.changed_ids), has_news=bool(facts.changed_ids), keep=keep,
        )

    return _reading(make)
