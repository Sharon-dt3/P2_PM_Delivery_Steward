"""A --tracker-only P2 can propose the tracker and risk batches from P1's record, once a day, and post nothing.

PM_TRACKER_ONLY_BATCHES=1 adds one job a day for each channel (add_batch_jobs). It reads the day's record, proposes the two batches through the same
routine the briefs use, and does nothing on a day without a record or a day the channel does not work.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from spine.approval.proposals import PENDING, ProposalStore

from pm.channel.record import record_file
from pm.jobs import channel_brief_job as job
from pm.scheduling.channel_briefs import add_batch_jobs, run_channel_batches
from pm.scheduling.config import default_project_schedule_config

CHANNEL = "19:proj-gamma@thread.tacv2"
DAY = "2026-09-18"  # a Friday
MOMENT = datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)
SATURDAY = datetime(2026, 9, 19, 12, 0, tzinfo=timezone.utc)
RECORD = {
    "schema_version": "1.0", "channel_id": CHANNEL, "channel_display_name": "Project Gamma", "date": DAY, "allowlisted": True,
    "roster": [], "generated_at": f"{DAY}T11:30:00+00:00", "participation": [], "decisions": [], "questions": [],
    "updates": [{"message_id": "m1", "text": "PM-016 export bug is fixed and in review.", "quote": None}],
    "blockers": [{"message_id": "m6", "text": "The adapter payload shape is undocumented.", "quote": None}],
}


@pytest.fixture()
def config():
    return default_project_schedule_config(channel_id=CHANNEL)


def write_record(directory: Path, data=None) -> Path:
    path = record_file(directory, CHANNEL, DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data or RECORD), encoding="utf-8")
    return path


def types(db) -> list[str]:
    store = ProposalStore(db)
    return sorted(p.type for p in store.list_by_status(PENDING))


def test_it_proposes_both_batches_from_the_days_record_and_posts_nothing(seeded_db_path, tmp_path, config):
    write_record(tmp_path)

    result = job.run_channel_batches_job(config, "Project Gamma", moment=MOMENT, db_path=seeded_db_path, outcomes_dir=tmp_path)

    assert result.status == job.BATCHES_PROPOSED
    assert "tracker: proposed" in result.batches and "risk: proposed" in result.batches
    assert types(seeded_db_path) == ["channel_risk_entries", "channel_tracker_changes"]
    assert result.proposal_id is None and result.message is None  # no brief, so nothing for a channel


def test_a_second_read_of_the_same_record_proposes_nothing_new(seeded_db_path, tmp_path, config):
    write_record(tmp_path)
    job.run_channel_batches_job(config, "Project Gamma", moment=MOMENT, db_path=seeded_db_path, outcomes_dir=tmp_path)

    again = job.run_channel_batches_job(config, "Project Gamma", moment=MOMENT, db_path=seeded_db_path, outcomes_dir=tmp_path)

    assert "nothing new" in again.batches
    assert len(types(seeded_db_path)) == 2


def test_a_day_without_a_record_proposes_nothing_and_says_so(seeded_db_path, tmp_path, config):
    result = job.run_channel_batches_job(config, "Project Gamma", moment=MOMENT, db_path=seeded_db_path, outcomes_dir=tmp_path)

    assert result.status == job.NO_DATA
    assert types(seeded_db_path) == []


def test_an_older_record_is_not_taken_for_todays(seeded_db_path, tmp_path, config):
    older = record_file(tmp_path, CHANNEL, "2026-09-17")
    older.parent.mkdir(parents=True, exist_ok=True)
    older.write_text(json.dumps({**RECORD, "date": "2026-09-17"}), encoding="utf-8")

    result = job.run_channel_batches_job(config, "Project Gamma", moment=MOMENT, db_path=seeded_db_path, outcomes_dir=tmp_path)

    assert result.status == job.NO_DATA
    assert types(seeded_db_path) == []


def test_a_non_working_day_does_nothing(seeded_db_path, tmp_path, config):
    write_record(tmp_path)

    result = job.run_channel_batches_job(config, "Project Gamma", moment=SATURDAY, db_path=seeded_db_path, outcomes_dir=tmp_path)

    assert result.status == job.SKIPPED_NON_WORKING_DAY
    assert types(seeded_db_path) == []


def test_the_scheduler_gets_one_batches_job_a_day_for_each_channel(seeded_db_path, config):
    scheduler = BackgroundScheduler()

    add_batch_jobs(scheduler, [(config, "Project Gamma")], db_path=seeded_db_path)

    assert [j.id for j in scheduler.get_jobs()] == [f"pm:batches:{CHANNEL}"]


def test_the_batches_job_proposes_a_read_only_trackers_changes_too(monkeypatch, tmp_path):
    """It did before the two copies were one, and the operator asked for it by name (PM_TRACKER_ONLY_BATCHES=1)."""
    from pm.jobs import channel_brief_job as job

    seen = []
    view = job.TrackerView(items=(), risks=(), writable=False)
    monkeypatch.delenv("PM_CHANNEL_BATCHES", raising=False)
    monkeypatch.setattr(job.TrackerView, "from_adapters", classmethod(lambda cls, tracker, risks: view))
    monkeypatch.setattr(job, "get_tracker", lambda **kwargs: None)
    monkeypatch.setattr(job, "consume", lambda path, given, **kwargs: seen.append(given.writable) or type("Done", (), {"refused": "x"})())

    job._propose_batches(tmp_path / "record.json", tmp_path / "pm.db", "c", read_only_too=True)
    job._propose_batches(tmp_path / "record.json", tmp_path / "pm.db", "c")

    assert seen == [True, False]


# --- a summary that is saved after the job's own time (2026-12-29) ----------------------------------------------------------------------


class Clock:
    """Time that passes only when the job sleeps; `then` runs at each sleep."""

    def __init__(self, then=lambda slept: False):
        self.now, self.slept, self.then = 0.0, 0, then

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds
        self.slept += 1
        return self.then(self.slept)


def fire(config, db, directory, clock, **more):
    return run_channel_batches(config, "Project Gamma", db_path=db, outcomes_dir=directory, sleep=clock.sleep, clock=clock, **more)


@pytest.fixture()
def today(monkeypatch):
    """A scheduled run is made for now; the job's clock is set to the record's day."""

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return MOMENT.astimezone(tz)

    monkeypatch.setattr(job, "datetime", Fixed)


def test_the_batches_job_waits_for_a_summary_saved_after_its_time(seeded_db_path, tmp_path, config, today):
    def saved_on_the_third_wait(slept):
        if slept == 3:
            write_record(tmp_path)
        return False

    clock = Clock(saved_on_the_third_wait)

    result = fire(config, seeded_db_path, tmp_path, clock, wait=timedelta(minutes=60))

    assert result.status == job.BATCHES_PROPOSED and clock.slept == 3
    assert types(seeded_db_path) == ["channel_risk_entries", "channel_tracker_changes"]


def test_it_gives_up_when_no_summary_comes(seeded_db_path, tmp_path, config, today):
    clock = Clock()

    result = fire(config, seeded_db_path, tmp_path, clock, wait=timedelta(minutes=5))

    assert result.status == job.NO_DATA and clock.slept == 5
    assert types(seeded_db_path) == []


def test_it_stops_waiting_when_the_scheduler_is_closing_and_says_it_is_not_done(seeded_db_path, tmp_path, config, today):
    clock = Clock(lambda slept: True)

    result = fire(config, seeded_db_path, tmp_path, clock, wait=timedelta(minutes=60))

    assert clock.slept == 1 and result.not_done_reason


def test_a_run_made_for_a_past_moment_does_not_wait(seeded_db_path, tmp_path, config):
    clock = Clock()

    result = fire(config, seeded_db_path, tmp_path, clock, moment=MOMENT, wait=timedelta(minutes=60))

    assert result.status == job.NO_DATA and clock.slept == 0
