"""What changed in the tracker today, posted to a real channel at the end of the day (the end-of-day DELTA, scheduled live).

The end-of-day job built for the seeded project compares the tracker at the day's morning with the tracker now and says what shipped, what became blocked, what is
still pending and what else changed. Each item that changed is one line however many times it moved. This job runs that same machinery for a real channel:

  - the evening state is read now and not stored (nothing is written to the database to produce it);
  - the morning state is the day's stored morning snapshot if one exists, otherwise rebuilt from the tracker's own transition history, and the summary says which;
  - a day on which nothing changed is SKIPPED: no model call, no proposal, no message. A channel is not told "nothing changed" every evening;
  - what is made is PROPOSED, like every other post: it has its own key (the channel's evening summary uses the same type, target and day) and its own title,
    "Tracker changes", so a person can tell them apart.

The model words facts the code has already computed; a line it cannot ground is shown as the recorded fact. A model that is down loses nothing (see
pm.reporting.end_of_day_summary).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from spine.config.calendar import is_working_day

from pm.adapters.tracker_factory import get_tracker
from pm.approval.proposals import propose_tracker_delta
from pm.approval.service import ApprovalPolicy
from pm.jobs.end_of_day_job import _morning_snapshot
from pm.jobs.proposal_flow import propose_for_approval
from pm.mirror.hook import mirrored
from pm.reporting.end_of_day_facts import compute_end_of_day_facts
from pm.reporting.end_of_day_summary import EndOfDaySummary, generate_end_of_day_summary
from pm.scheduling.config import ProjectScheduleConfig
from pm.state.diff import compute_delta
from pm.state.snapshot import build_current_snapshot
from pm.storage.db import DEFAULT_DB_PATH

SKIPPED_NON_WORKING_DAY = "skipped_non_working_day"
SKIPPED_QUIET = "skipped_quiet"  # nothing in the tracker changed today: nothing is proposed
SUMMARISED = "summarised"
FAILED = "failed"  # the comparison or the summary could not be made; nothing is proposed


@dataclass
class TrackerDeltaResult:
    channel_id: str
    channel_name: str
    status: str
    detail: str
    changed_items: list[str]
    summary: EndOfDaySummary | None = None
    morning_source: str | None = None
    delivery_status: str | None = None
    delivery_detail: str | None = None
    proposal_id: str | None = None


@mirrored
def run_tracker_delta_job(
    config: ProjectScheduleConfig,
    channel_name: str,
    gateway,
    *,
    moment: datetime | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    publisher=None,
    policy: ApprovalPolicy | None = None,
) -> TrackerDeltaResult:
    """Idempotent for a channel and day: a second run finds the proposal the first made."""
    resolved = moment or datetime.now(timezone.utc)
    local_day = resolved.astimezone(ZoneInfo(config.timezone)).date()
    base = {"channel_id": config.channel_id, "channel_name": channel_name}

    if not is_working_day(local_day, config):
        return TrackerDeltaResult(**base, status=SKIPPED_NON_WORKING_DAY, detail=f"{local_day} is not a working day for {channel_name}", changed_items=[])

    try:
        evening = build_current_snapshot(db_path=db_path, taken_at=resolved.isoformat(), tz_name=config.timezone)
        morning, source = _morning_snapshot(config, evening, local_day, db_path)
        delta = compute_delta(morning, evening, get_tracker(db_path=db_path))
        facts = compute_end_of_day_facts(delta, morning, evening, morning_source=source)
    except Exception as exc:  # noqa: BLE001 - a failed comparison must not take the scheduler down
        return TrackerDeltaResult(**base, status=FAILED, detail=f"the tracker comparison failed: {type(exc).__name__}: {exc}", changed_items=[])

    if not facts.changed_ids:
        return TrackerDeltaResult(**base, status=SKIPPED_QUIET, detail="nothing in the tracker changed today: nothing proposed", changed_items=[], morning_source=source)

    try:
        summary = generate_end_of_day_summary(facts, gateway)
    except Exception as exc:  # noqa: BLE001
        return TrackerDeltaResult(**base, status=FAILED, detail=f"the summary failed: {type(exc).__name__}: {exc}", changed_items=list(facts.changed_ids), morning_source=source)

    status, detail, proposal_id = propose_for_approval(
        lambda: propose_tracker_delta(summary, config, local_date=local_day.isoformat(), taken_at=evening.taken_at, db_path=db_path),
        local_date=local_day.isoformat(), db_path=db_path, publisher=publisher, policy=policy,
    )
    return TrackerDeltaResult(
        **base, status=SUMMARISED, detail=f"{len(facts.changed_ids)} changed item(s) in the tracker today, from the {source} morning state", changed_items=list(facts.changed_ids),
        summary=summary, morning_source=source, delivery_status=status, delivery_detail=detail, proposal_id=proposal_id,
    )
