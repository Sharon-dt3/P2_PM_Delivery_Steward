"""Make the weekly status report (PM-29/PM-30): store three project snapshots a week apart, compute the report from the STORED copies, check it recomputes,
and offer it as a proposal. That draft proposal is never sent: nothing carries its type out, so a person can read it, save it as the final file or reject it.

The same report is also put up for each channel named to the job as a message (`weekly_report_publish`), through the one routine the briefs use
(pm.jobs.proposal_flow): with auto-approve on and nothing held back it posts by itself, otherwise it waits for a person. A report that does not recompute
is not offered in either form.

Reading the snapshots back from storage before computing (not using the objects just built) is the point: the figures are exactly what a later reader of
the stored snapshots would get, which is what PM-30 asserts.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from pm.approval.proposals import NOT_ATTEMPTED, propose_weekly_report, propose_weekly_report_post
from pm.jobs.proposal_flow import propose_for_approval
from pm.reporting.weekly import WeeklyFacts, compute_weekly_facts, render_weekly_report
from pm.reporting.weekly_check import check_report
from pm.reporting.weekly_narrative import Narrative, generate_narrative
from pm.risklog.runtime import follow_the_log
from pm.scheduling.config import ProjectScheduleConfig
from pm.state.snapshot import ProjectSnapshot, build_current_snapshot
from pm.state.store import DuplicateSnapshotError, read_snapshot, save_snapshot
from pm.storage.db import DEFAULT_DB_PATH

WEEK = timedelta(days=7)


@dataclass(frozen=True)
class WeeklyPost:
    """What became of the report for one channel."""

    channel: str
    status: str  # proposed | already_proposed | failed | auto_sent | auto_send_failed (see pm.approval.proposals)
    detail: str
    proposal_id: str | None = None


@dataclass(frozen=True)
class WeeklyReport:
    facts: WeeklyFacts
    narrative: Narrative
    text: str
    problems: list[str]  # what did not recompute; empty when every figure does
    proposal_id: str | None = None
    created: bool = False
    posts: tuple[WeeklyPost, ...] = ()


def _stored(moment: datetime, db_path, timezone_name: str) -> ProjectSnapshot:
    taken_at = moment.astimezone(timezone.utc).isoformat()
    try:
        save_snapshot(build_current_snapshot(db_path, taken_at=taken_at, tz_name=timezone_name), db_path)
    except DuplicateSnapshotError:
        pass  # this moment was already stored: the report uses what is stored
    return read_snapshot(taken_at, db_path)


def run_weekly_report_job(
    moment: datetime | None = None, *, db_path: str | Path = DEFAULT_DB_PATH, timezone_name: str = "Asia/Colombo", propose: bool = True,
    gateway=None, channels: Sequence[tuple[ProjectScheduleConfig, str]] = (), publisher=None, policy=None,
) -> WeeklyReport:
    """`gateway` is the model that writes the narrative; with None there is no narrative and the report is the quantities alone. `channels` are (config, display name)
    pairs the report is also put up for as a message; `publisher` and `policy` are for the tests and default to the live ones."""
    now = moment or datetime.now(timezone.utc)
    follow_the_log(db_path)  # an edit made in the risk log file by hand
    end, start, previous = (_stored(now - n * WEEK, db_path, timezone_name) for n in (0, 1, 2))
    facts = compute_weekly_facts(end, start, previous)
    narrative = generate_narrative(facts, gateway) if gateway is not None else Narrative()
    text = render_weekly_report(facts, narrative if gateway is not None else None)
    problems = check_report(facts, text, end, start, previous)  # the narrative's text is checked too: a number the model brought in is not a figure
    if not propose or problems:  # a report that does not recompute is never offered: say what is wrong instead
        return WeeklyReport(facts, narrative, text, problems)
    proposal, created = propose_weekly_report(
        text=text, figures=[f.model_dump() for f in facts.figures],
        snapshots={"end": end.taken_at, "start": start.taken_at, "previous": previous.taken_at}, week_ending=facts.week_ending, db_path=db_path,
        narrative={"lines": [{"text": line.text, "reference_id": line.message_id, "quote": line.quote} for line in narrative.lines],
                   "dropped": narrative.dropped, "closing": narrative.closing, "closing_refusals": narrative.closing_refusals} if gateway is not None else None,
    )
    snapshots = {"end": end.taken_at, "start": start.taken_at, "previous": previous.taken_at}
    if created:  # the operator may have removed the approval for saving it (never for sending it): see pm.approval.gates
        from pm.approval.service import auto_apply_made  # here, not at the top: the service imports the report types from this side

        auto_apply_made(proposal, db_path, channel_ids=tuple(i for config, _ in channels for i in (config.channel_id, config.publish_channel_id) if i))
    posts = tuple(
        _post(config, name, text, facts.week_ending, narrative.dropped, snapshots, db_path=db_path, publisher=publisher, policy=policy) for config, name in channels
    )
    return WeeklyReport(facts, narrative, text, problems, proposal.id, created, posts)


def _post(config: ProjectScheduleConfig, name: str, text: str, week_ending: str, dropped: list[dict], snapshots: dict[str, str], *, db_path, publisher, policy) -> WeeklyPost:
    """The report for one channel, through the routine the briefs use. A failure is reported here and never raised: the draft is already made."""
    try:
        status, detail, proposal_id = propose_for_approval(
            lambda: propose_weekly_report_post(text, config, week_ending=week_ending, dropped=dropped, snapshots=snapshots, db_path=db_path),
            local_date=week_ending, db_path=db_path, publisher=publisher, policy=policy,
        )
    except Exception as exc:  # noqa: BLE001 - one channel's failure must not stop the others or lose the draft
        return WeeklyPost(name, NOT_ATTEMPTED, f"{type(exc).__name__}: {exc}")
    return WeeklyPost(name, status, detail, proposal_id)
