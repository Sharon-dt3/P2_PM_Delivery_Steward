"""When the tracker delta runs, per real channel: a few minutes after the channel's evening summary, in the channel's own timezone and on its own working days.

Opt-in (PM_TRACKER_DELTA=1, or --tracker-delta on the scheduler), so a scheduler started the old way is unchanged. It needs the channels the briefs run for: it posts
to each of them, and it reads the same project-wide tracker for each. A day on which nothing changed makes no post (see pm.jobs.tracker_delta_job).
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta
from pathlib import Path

from spine.scheduling.scheduler import ScheduleSpec, add_scheduled_jobs

from pm.jobs.tracker_delta_job import run_tracker_delta_job
from pm.scheduling.config import ProjectScheduleConfig
from pm.storage.db import DEFAULT_DB_PATH

ENV_ENABLED = "PM_TRACKER_DELTA"
DELTA_AFTER_EVENING_MINUTES = 5  # after the channel's evening summary (digest + 15), so the two messages do not land together
JOB_PREFIX = "pm:tracker_delta:"


def enabled() -> bool:
    return os.environ.get(ENV_ENABLED, "") == "1"


def delta_time(config: ProjectScheduleConfig) -> time:
    """The time the delta runs in the channel's timezone: its evening summary time plus a few minutes."""
    shifted = datetime.combine(date(2000, 1, 1), config.end_of_day_time) + timedelta(minutes=DELTA_AFTER_EVENING_MINUTES)
    if shifted.date() != date(2000, 1, 1):  # an evening summary just before midnight: the delta must not slip into the next day's calendar
        return time(23, 59)
    return shifted.time().replace(second=0, microsecond=0)


def job_id(config: ProjectScheduleConfig) -> str:
    return f"{JOB_PREFIX}{config.channel_id}"


def add_tracker_delta_jobs(scheduler, entries: list[tuple[ProjectScheduleConfig, str]], gateway, *, db_path: str | Path = DEFAULT_DB_PATH, publisher=None):
    """Add one delta job per channel to an existing scheduler. `entries` is what add_channel_brief_jobs returned: (config, display name) per channel."""
    def to_spec(entry: tuple[ProjectScheduleConfig, str]) -> ScheduleSpec:
        config, _name = entry
        return ScheduleSpec(job_id=job_id(config), timezone=config.timezone, working_days=config.working_days, non_working_dates=config.non_working_dates,
                            scheduled_time=delta_time(config))

    add_scheduled_jobs(
        scheduler, entries, to_spec=to_spec, job_fn=run_tracker_delta_job,
        job_kwargs=lambda entry: {"config": entry[0], "channel_name": entry[1], "gateway": gateway, "db_path": db_path, "publisher": publisher},
    )
    return entries
