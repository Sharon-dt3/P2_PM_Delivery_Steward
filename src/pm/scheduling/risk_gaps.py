"""When gap detection runs: once a day for the whole project, shortly after the first channel's morning brief, in that channel's timezone and on its working days.

Opt-in (PM_RISK_GAPS=1, or --risk-gaps on the scheduler). The risk log and the tracker are one project-wide store, so one job is enough however many channels there are;
running it per channel would only repeat the same check. The proposals it makes arrive as approval cards, like every other proposal.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

from spine.scheduling.scheduler import ScheduleSpec, add_scheduled_jobs

from pm.jobs.risk_gap_job import run_risk_gap_job
from pm.scheduling.config import ProjectScheduleConfig
from pm.storage.db import DEFAULT_DB_PATH

ENV_ENABLED = "PM_RISK_GAPS"
AFTER_MORNING_MINUTES = 10  # after the channel's morning brief, so a person sees the brief first and the cards after
JOB_ID = "pm:risk_gaps"


def enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "") == "1"


def run_time(config: ProjectScheduleConfig) -> time:
    shifted = datetime.combine(date(2000, 1, 1), config.morning_brief_time) + timedelta(minutes=AFTER_MORNING_MINUTES)
    return shifted.time().replace(second=0, microsecond=0)  # a morning time within ten minutes of midnight is not a case this has


def add_risk_gap_job(scheduler, entries: list[tuple[ProjectScheduleConfig, str]], *, db_path: str | Path = DEFAULT_DB_PATH, gateway_kind: str = "llm") -> ProjectScheduleConfig | None:
    """Add the one project-wide job, on the first channel's calendar. `entries` is what add_channel_brief_jobs returned. Returns the config it runs on, or None when
    there is no channel to take a calendar from."""
    if not entries:
        return None
    config = entries[0][0]
    add_scheduled_jobs(
        scheduler, [config],
        to_spec=lambda c: ScheduleSpec(job_id=JOB_ID, timezone=c.timezone, working_days=c.working_days, non_working_dates=c.non_working_dates, scheduled_time=run_time(c)),
        job_fn=run_risk_gap_job, job_kwargs=lambda c: {"config": c, "gateway_kind": gateway_kind, "db_path": db_path},
    )
    return config
