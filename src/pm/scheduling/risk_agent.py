"""When the risk follow-up agent runs: once a day for the whole project, a little after gap detection, on the first channel's calendar.

Opt-in (PM_RISK_AGENT=1, or --risk-agent on the scheduler). Observe-only: it writes judgements and posts nothing.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

from spine.scheduling.scheduler import ScheduleSpec, add_scheduled_jobs

from pm.jobs.risk_agent_job import run_risk_agent_job
from pm.scheduling.config import ProjectScheduleConfig
from pm.storage.db import DEFAULT_DB_PATH

ENV_ENABLED = "PM_RISK_AGENT"
AFTER_MORNING_MINUTES = 25  # after the gap detector (10 minutes), so the log it reads already holds anything that was just proposed
JOB_ID = "pm:risk_agent"


def enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "") == "1"


def run_time(config: ProjectScheduleConfig) -> time:
    shifted = datetime.combine(date(2000, 1, 1), config.morning_brief_time) + timedelta(minutes=AFTER_MORNING_MINUTES)
    return shifted.time().replace(second=0, microsecond=0)


def add_risk_agent_job(scheduler, entries: list[tuple[ProjectScheduleConfig, str]], *, db_path: str | Path = DEFAULT_DB_PATH) -> ProjectScheduleConfig | None:
    """Add the one project-wide job on the first channel's calendar. Returns the config it runs on, or None when there is no channel to take one from."""
    if not entries:
        return None
    config = entries[0][0]
    add_scheduled_jobs(
        scheduler, [config],
        to_spec=lambda c: ScheduleSpec(job_id=JOB_ID, timezone=c.timezone, working_days=c.working_days, non_working_dates=c.non_working_dates, scheduled_time=run_time(c)),
        job_fn=run_risk_agent_job, job_kwargs=lambda c: {"config": c, "db_path": db_path},
    )
    return config
