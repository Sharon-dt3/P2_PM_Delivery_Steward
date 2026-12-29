"""When the channel briefs run: per real channel, in the channel's own timezone and on its own working days (from P1's channel config).

  morning   08:00, a brief of what the team said on the last working day
  evening   P1's daily digest time + EVENING_AFTER_DIGEST_MINUTES: P1 writes the day's outcome record after its digest, so the evening
            summary of the day waits for it (a channel whose digest is 17:30 gets 17:45), never reads a record that is not written yet.
            That time is the backstop: from the digest time the scheduler looks each minute, and makes the brief as soon as the record
            is saved (watch_for_summaries). A record that is later than the brief's own time is waited for (run_evening_brief)

Channels are named (P1's display_name, e.g. "p1-agent-test") or given by id, and must be on P1's allowlist or named by this P2 itself
(pm.scheduling.own_channels, how an instance posts to the channel picked for it).

The same channels are where the other scheduled posts go (the tracker delta, gap detection), so listing them (channel_entries) is separate from scheduling the
briefs (add_channel_brief_jobs): a scheduler started with --tracker-only lists them and schedules a brief only when the tracker is to be in it.
"""

from __future__ import annotations

import functools
import logging
import os
import threading
import time as _time
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from spine.scheduling.scheduler import ScheduleSpec, add_scheduled_jobs

from pm.channelbrief.facts import EVENING, MORNING
from pm.jobs.channel_brief_job import (
    NO_DATA,
    RECORD_NOT_WRITTEN_YET,
    run_channel_batches_job,
    run_channel_brief_job,
)
from pm.scheduling.config import (
    P1_CHANNEL_CONFIG_DIR,
    ProjectScheduleConfig,
    default_project_schedule_config,
)
from pm.scheduling.own_channels import own_calendar, own_channels, own_morning_at
from pm.storage.db import DEFAULT_DB_PATH

MORNING_AT = time(8, 0)
EVENING_AFTER_DIGEST_MINUTES = 15
ENV_EVENING_WAIT_MINUTES = "PM_EVENING_WAIT_MINUTES"  # how long a scheduled evening brief keeps asking for P1's record when it is not written yet; 0 turns it off
DEFAULT_EVENING_WAIT_MINUTES = 60
EVENING_ASK_EVERY_SECONDS = 60
ENV_EVENING_EARLY = "PM_EVENING_EARLY"  # "0": the evening brief is made only at its own time, not as soon as the record is saved
EARLY_LOOK_EVERY_SECONDS = 60
ENV_MESSAGE_LABEL = "PM_MESSAGE_LABEL"  # names this P2 on what it posts when more than one posts to a channel, e.g. [Azure DevOps]


logger = logging.getLogger(__name__)
_STOPPING = threading.Event()  # set when the scheduler is being shut down, so a brief that is waiting for P1's record does not hold the process up
_SENDING = threading.Lock()  # one brief is made at a time: the early look and the brief's own time cannot both propose it


def stop_waiting() -> None:
    """Call when the scheduler is shut down: an evening brief that is waiting for P1's record gives up at once, and the next start makes it up as it always did."""
    _STOPPING.set()


def evening_wait() -> timedelta | None:
    """How long an evening brief waits for P1's record, from PM_EVENING_WAIT_MINUTES; None when it is 0 (it does not wait). A value that cannot be read says what is wrong."""
    raw = (os.environ.get(ENV_EVENING_WAIT_MINUTES) or str(DEFAULT_EVENING_WAIT_MINUTES)).strip()
    try:
        minutes = float(raw)
    except ValueError:
        raise ValueError(f"{ENV_EVENING_WAIT_MINUTES} must be a number of minutes (0 turns waiting off); got {raw!r}") from None
    if minutes < 0:
        raise ValueError(f"{ENV_EVENING_WAIT_MINUTES} must not be negative; got {raw!r}")
    return timedelta(minutes=minutes) if minutes else None


def _asking_until_recorded(make, *, moment, wait: timedelta | None, every: float, sleep, clock):
    """Run a job that reads P1's record for today. P1 writes it after its digest, which can be later than the job's own time, so `make(holding)` is asked
    again every `every` seconds while the record is still to come; once the wait has passed it is asked a last time with `holding` False. A run made for a
    given moment (a catch-up, a full cycle, a hand run) is made once, with `holding` None: a record for a day that is over will not change by waiting."""
    limit = evening_wait() if wait is None else wait
    if moment is not None or not limit:
        return make(None)
    deadline = clock() + limit.total_seconds()
    holding = True
    result = make(holding)
    while holding and _is_waiting_for_record(result):
        logger.info("%s: P1's record for the day is not written yet; asking again in %s seconds", result.channel_name, every)
        if sleep(every):  # the scheduler is closing
            return replace(result, not_done_reason="stopped while waiting for the day's work summary; the next start makes this up")
        holding = clock() < deadline
        result = make(holding)
    return result


@functools.wraps(run_channel_brief_job)
def run_evening_brief(*args, wait: timedelta | None = None, every: float = EVENING_ASK_EVERY_SECONDS, sleep=_STOPPING.wait, clock=_time.monotonic, **kwargs):
    """The evening brief as the scheduler fires it. While P1's record is still to come the brief proposes nothing, with or without tracker news; when the
    wait has passed it goes out with what there is, saying the chat is missing. It is the same job throughout, so the catch-up ledger sees one run."""
    def make(holding):
        with _SENDING:
            return run_channel_brief_job(*args, **kwargs, **({} if holding is None else {"hold_for_record": holding}))

    return _asking_until_recorded(make, moment=kwargs.get("moment"), wait=wait, every=every, sleep=sleep, clock=clock)


@functools.wraps(run_channel_batches_job)
def run_channel_batches(*args, wait: timedelta | None = None, every: float = EVENING_ASK_EVERY_SECONDS, sleep=_STOPPING.wait, clock=_time.monotonic, **kwargs):
    """The batches job as the scheduler fires it: it waits for the day's record as the evening brief does, so a late summary's chat is not lost."""
    return _asking_until_recorded(
        lambda _holding: run_channel_batches_job(*args, **kwargs), moment=kwargs.get("moment"), wait=wait, every=every, sleep=sleep, clock=clock,
    )


def send_early(entries, sent: set, *, now: datetime, **job_options) -> None:
    """One look: for each channel whose evening brief is due within EVENING_AFTER_DIGEST_MINUTES, make it now if the day's record is saved. `sent`
    holds the (channel, day) pairs already dealt with. Never raises: the brief's own time still comes."""
    for config, name in entries:
        local = now.astimezone(ZoneInfo(config.timezone))
        due = datetime.combine(local.date(), config.end_of_day_time, tzinfo=local.tzinfo)
        key = (config.channel_id, local.date())
        if key in sent or not due - timedelta(minutes=EVENING_AFTER_DIGEST_MINUTES) <= local < due:
            continue
        try:
            with _SENDING:
                result = run_channel_brief_job(config, name, EVENING, only_with_record=True, **job_options)
        except Exception as exc:  # noqa: BLE001 - as above
            logger.warning("evening_brief_early_look_failed channel=%s error=%s: %s", name, type(exc).__name__, exc)
            continue
        if result.status != NO_DATA:
            sent.add(key)
            logger.info("%s: the day's work summary is saved; the evening brief is made now: %s", name, result.delivery_detail or result.detail)


def watch_for_summaries(entries, *, every: float = EARLY_LOOK_EVERY_SECONDS, stop: threading.Event = _STOPPING,
                        clock=lambda: datetime.now(timezone.utc), **job_options) -> threading.Thread | None:
    """Start looking for each channel's record, so that its evening brief goes as soon as it is saved. `job_options` go to run_channel_brief_job, as
    the scheduled job's do. None where there is nothing to watch or PM_EVENING_EARLY=0."""
    if not entries or os.environ.get(ENV_EVENING_EARLY, "1") == "0":
        return None

    def watch() -> None:
        sent: set = set()
        while not stop.wait(every):
            send_early(entries, sent, now=clock(), **job_options)

    thread = threading.Thread(target=watch, name="pm-summary-watch", daemon=True)
    thread.start()
    return thread


def _is_waiting_for_record(result) -> bool:
    return result.status == NO_DATA and result.record_code == RECORD_NOT_WRITTEN_YET


class UnknownChannel(ValueError):
    """A channel name or id that is not on P1's allowlist."""


def resolve_channel(name_or_id: str, config_dir: str | Path = P1_CHANNEL_CONFIG_DIR) -> tuple[str, str]:
    """(channel id, display name) for a channel given by display name (any case) or id. Raises UnknownChannel for anything neither named here nor allowlisted."""
    from p1.config.loader import ChannelConfigStore

    wanted = name_or_id.strip().lower()
    for channel_id, display in own_channels().items():
        if wanted in (channel_id.lower(), display.lower()):
            return channel_id, display
    store = ChannelConfigStore(config_dir)
    for channel_id in store.list_allowlisted_channels():
        cfg = store.get_channel_config(channel_id)
        if wanted in (channel_id.lower(), cfg.display_name.strip().lower()):
            return channel_id, cfg.display_name
    raise UnknownChannel(f"{name_or_id!r} is not an allowlisted channel in {config_dir}")


def channel_schedule_config(channel_id: str, config_dir: str | Path = P1_CHANNEL_CONFIG_DIR) -> ProjectScheduleConfig:
    from p1.config.loader import ChannelConfigStore

    if channel_id in own_channels():
        timezone, working_days, evening_at = own_calendar()
        return ProjectScheduleConfig(
            channel_id=channel_id, timezone=timezone, working_days=working_days, morning_brief_time=own_morning_at(), end_of_day_time=evening_at,
        )
    digest = ChannelConfigStore(config_dir).get_channel_config(channel_id).daily_digest_time
    evening = (datetime.combine(date(2000, 1, 1), digest) + timedelta(minutes=EVENING_AFTER_DIGEST_MINUTES)).time().replace(second=0, microsecond=0)
    return default_project_schedule_config(channel_id=channel_id, config_dir=config_dir, morning_brief_time=MORNING_AT, end_of_day_time=evening)


def _spec(kind: str):
    def to_spec(entry: tuple[ProjectScheduleConfig, str]) -> ScheduleSpec:
        config, _name = entry
        return ScheduleSpec(
            job_id=f"pm:channel_{kind}:{config.channel_id}", timezone=config.timezone, working_days=config.working_days,
            non_working_dates=config.non_working_dates, scheduled_time=config.morning_brief_time if kind == MORNING else config.end_of_day_time,
        )

    return to_spec


def message_label() -> str:
    """The label from the environment, ready to put in front of a title ("[Azure DevOps] "), or "" for none."""
    label = os.environ.get(ENV_MESSAGE_LABEL, "").strip()
    return f"{label} " if label else ""


def channel_entries(channels: list[str], config_dir: str | Path = P1_CHANNEL_CONFIG_DIR) -> list[tuple[ProjectScheduleConfig, str]]:
    """(config, display name) for each named channel: its own timezone and working days, and the label its posts carry. Schedules nothing."""
    label = message_label()
    entries: list[tuple[ProjectScheduleConfig, str]] = []
    for name in channels:
        channel_id, display = resolve_channel(name, config_dir)
        entries.append((channel_schedule_config(channel_id, config_dir).model_copy(update={"message_label": label}), display))
    return entries


def add_channel_brief_jobs(scheduler, channels: list[str], *, db_path: str | Path = DEFAULT_DB_PATH, publisher=None,
                           config_dir: str | Path = P1_CHANNEL_CONFIG_DIR, morning_tracker: bool = False, evening_tracker: bool = False):
    """Add a morning and an evening job for each named channel to an existing scheduler. With `morning_tracker` or `evening_tracker` that brief also
    carries the tracker's part (pm.channelbrief.tracker_section). Returns [(config, display name)] for the banner."""
    entries = channel_entries(channels, config_dir)
    for kind, with_tracker in ((MORNING, morning_tracker), (EVENING, evening_tracker)):
        add_brief_jobs(scheduler, entries, kind, db_path=db_path, publisher=publisher, **({"tracker": True} if with_tracker else {}))
    return entries


def add_brief_jobs(scheduler, entries, kind: str, **job_options) -> None:
    """One kind of brief for each channel in `entries` (see channel_entries). `job_options` go to run_channel_brief_job."""
    add_scheduled_jobs(
        scheduler, entries, to_spec=_spec(kind), job_fn=run_evening_brief if kind == EVENING else run_channel_brief_job,
        job_kwargs=lambda entry: {"config": entry[0], "channel_name": entry[1], "kind": kind, **job_options},
    )


def add_batch_jobs(scheduler, entries, *, db_path: str | Path = DEFAULT_DB_PATH) -> None:
    """For a --tracker-only scheduler that is to propose the tracker and risk batches from the chat (PM_TRACKER_ONLY_BATCHES=1): one job a day for each
    channel, when the evening brief would run, or as soon after as P1 has written the day's record. It posts nothing."""

    def to_spec(entry: tuple[ProjectScheduleConfig, str]) -> ScheduleSpec:
        config, _name = entry
        return ScheduleSpec(
            job_id=f"pm:batches:{config.channel_id}", timezone=config.timezone, working_days=config.working_days,
            non_working_dates=config.non_working_dates, scheduled_time=config.end_of_day_time,
        )

    add_scheduled_jobs(
        scheduler, entries, to_spec=to_spec, job_fn=run_channel_batches,
        job_kwargs=lambda entry: {"config": entry[0], "channel_name": entry[1], "db_path": db_path},
    )
