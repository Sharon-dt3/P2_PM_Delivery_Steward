"""The tracker's part of a morning brief when the work spans several projects: one short block for each, so that no project drops out for having no
sprint running, and one line for the projects where nothing is under way.

A block says the project's sprint if it has one, how much is blocked, under way and recently done, and lists what a reader acts on first: what is
blocked, then the sprint's open items, or without a sprint what is in progress, then what was finished. No model words it.
"""

from __future__ import annotations

from datetime import date, timedelta

from pm.adapters.tracker import Sprint, TrackerItem
from pm.channelbrief.tracker_render import NOBODY, Ticket
from pm.state.moments import parse_moment
from pm.state.snapshot import UNMAPPED, ProjectSnapshot

DONE_DAYS = 7
BLOCKED_LINES, SPRINT_LINES, OTHER_LINES, RISK_LINES = 5, 15, 3, 30
UNDER_WAY = ("in_progress", "in_review")
_WORDS = {"in_progress": "in progress", "in_review": "in review", "backlog": "not started"}


def project_of(item_id: str) -> str:
    return item_id.rsplit("-", 1)[0].upper()


def _in_order(item: TrackerItem) -> tuple[int, str]:
    return len(item.id), item.id  # RSA-2 before RSA-10


def spans_projects(items: list[TrackerItem]) -> bool:
    return len({project_of(i.id) for i in items}) > 1


def recently_done(item: TrackerItem, day: date) -> bool:
    return item.status == "done" and bool(item.done_at) and parse_moment(item.done_at).date() >= day - timedelta(days=DONE_DAYS)


def in_view(item: TrackerItem, day: date, running: set[str]) -> bool:
    """In a sprint running today, or blocked or under way whatever its sprint, or finished in the last few days."""
    return item.sprint_id in running or item.status == "blocked" or item.status in UNDER_WAY or recently_done(item, day)


def _ticket(item: TrackerItem, names: dict[str, str]) -> Ticket:
    holder = names.get(item.assignee_id, NOBODY) if item.assignee_id else NOBODY
    state = f"the tracker says {item.raw_status!r}" if item.status == UNMAPPED else _WORDS.get(item.status, item.status)
    return Ticket(item.id, item.title, f"{holder}, {state}")


def _sprint_words(sprint: Sprint, items: list[TrackerItem], day: date) -> str:
    start, end = date.fromisoformat(sprint.start_date), date.fromisoformat(sprint.end_date)
    mine = [i for i in items if i.sprint_id == sprint.id]
    done = sum(1 for i in mine if i.status == "done")
    return f"{sprint.display_name}, day {(day - start).days + 1} of {(end - start).days + 1}, {done} of {len(mine)} done"


def _block(items: list[TrackerItem], sprints: list[Sprint], names: dict[str, str], day: date) -> tuple[str, list[Ticket], int] | None:
    """(the block's heading, the tickets listed, how many more are in hand), or None when nothing is under way in the project."""
    blocked = sorted((i for i in items if i.status == "blocked"), key=_in_order)
    moving = sorted((i for i in items if i.status in UNDER_WAY), key=_in_order)
    done = sorted((i for i in items if recently_done(i, day)), key=lambda i: i.done_at, reverse=True)
    mine = [s for s in sprints if any(i.sprint_id == s.id for i in items)]
    if not (blocked or moving or done or mine):
        return None
    sprint_ids = {s.id for s in mine}
    planned = sorted((i for i in items if i.sprint_id in sprint_ids and i.status not in ("blocked", "done")), key=_in_order)
    listed = blocked[:BLOCKED_LINES] + (planned[:SPRINT_LINES] if mine else moving[:OTHER_LINES]) + done[:OTHER_LINES]
    shown = {i.id for i in listed}
    more = len({i.id for i in blocked + moving + done + planned} - shown)
    counts = f"{len(blocked)} blocked, {len(moving)} in progress or in review, {len(done)} done in {DONE_DAYS} days"
    sprint_words = "; ".join(_sprint_words(s, items, day) for s in mine) or "no sprint running"
    return f"{sprint_words}; {counts}", [_ticket(i, names) for i in listed], more


def render_by_project(
    everything: ProjectSnapshot, day: date, risks: list[Ticket], tracker_name: str,
) -> tuple[str, list[tuple[str, str, list[Ticket]]]]:
    """(the text, what each part of it rests on). `everything` is every item of the projects the brief covers, so that open work can be counted."""
    names = {p.id: p.display_name for p in everything.roster}
    running = sorted((s for s in everything.sprints if s.start_date <= day.isoformat() <= s.end_date), key=lambda s: (s.start_date, s.id))
    by_project: dict[str, list[TrackerItem]] = {}
    for item in everything.items:
        by_project.setdefault(project_of(item.id), []).append(item)

    blocks, quiet = [], []
    for project, items in by_project.items():
        block = _block(items, running, names, day)
        open_count = sum(1 for i in items if i.status != "done")
        if block:
            blocked = sum(1 for i in items if i.status == "blocked")
            has_sprint = any(i.sprint_id == s.id for s in running for i in items)
            moving = sum(1 for i in items if i.status in UNDER_WAY)
            blocks.append(((-blocked, not has_sprint, -moving, project), project, block))
        elif open_count:
            quiet.append((open_count, project))

    open_projects = len(blocks) + len(quiet)
    out = [
        f"{open_projects} projects have open work; {len(blocks)} have something under way, blocked, in a sprint or just finished.",
        f"Every line below is read from {tracker_name} or computed from it; none of it is generated.",
    ]
    found = []
    for _order, project, (summary, tickets, more) in sorted(blocks):
        out += ["", f"## {project}: {summary}", *[t.line() for t in tickets]]
        if more:
            out.append(f"- and {more} more")
        found.append((project, summary, tickets))
    out += ["", f"## Open risks ({len(risks)})", *([t.line() for t in risks[:RISK_LINES]] or ["- none recorded"])]
    if len(risks) > RISK_LINES:
        out.append(f"- and {len(risks) - RISK_LINES} more")
    found.append(("risk", "Open risks", risks))
    if quiet:
        out += ["", f"## Nothing under way ({len(quiet)})", "- " + ", ".join(f"{project} ({n} open)" for n, project in sorted(quiet, key=lambda q: (-q[0], q[1])))]
    return "\n".join(out), found
