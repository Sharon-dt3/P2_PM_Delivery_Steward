"""A message that did not go to Teams leaves its run not done: recorded as a failure, never sent twice from the job, and done once a person has sent it.
A run broken off while it waited is not done either, and is not recorded as skipped."""

from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest
from apscheduler.events import EVENT_JOB_EXECUTED, JobExecutionEvent
from apscheduler.schedulers.background import BackgroundScheduler
from spine.approval.proposals import APPROVED, ProposalStore
from spine.scheduling.catchup import CatchUp, RunLedger
from test_auto_approve import (
    MON,
    TEST_CHANNEL,
    TUE,
    _job,
    _real_policy,
    _Recording,
)

from pm.approval.service import send_approved
from pm.jobs import channel_brief_job, morning_brief_job
from pm.scheduling import catch_up as p2
from pm.scheduling import weekly_report as weekly

JOB = "pm:morning_brief:x"


def test_a_send_that_fails_is_not_done_and_a_second_run_neither_sends_nor_calls_it_done(seeded_db_path):
    policy, to = _real_policy(), {"publish_channel_id": TEST_CHANNEL}
    failed = _job(seeded_db_path, MON, policy, _Recording(fail=True), **to)
    assert failed.delivery_status == "auto_send_failed", failed.delivery_detail
    assert not p2.succeeded(JOB, failed)

    working = _Recording()
    again = _job(seeded_db_path, MON, policy, working, **to)
    assert ProposalStore(seeded_db_path).get(failed.proposal_id).status == APPROVED
    assert again.delivery_status == "auto_send_failed" and working.posts == []
    assert not p2.succeeded(JOB, again)

    send_approved(failed.proposal_id, publisher=working, policy=policy, db_path=seeded_db_path)
    after = _job(seeded_db_path, MON, policy, working, **to)
    assert after.delivery_status == "already_proposed" and len(working.posts) == 1
    assert p2.succeeded(JOB, after)


@pytest.mark.parametrize("delivery, done", [("auto_sent", True), ("proposed", True), ("already_proposed", True), ("auto_send_failed", False), ("failed", False)])
def test_a_brief_is_done_only_when_its_message_was_put_up_and_not_refused_by_teams(delivery, done):
    result = SimpleNamespace(status=channel_brief_job.PROPOSED_FROM_RECORD, delivery_status=delivery)

    assert p2.succeeded("pm:channel_evening:x", result) is done


def test_a_weekly_report_one_channel_did_not_get_is_not_done():
    report = SimpleNamespace(posts=(SimpleNamespace(status="auto_sent"), SimpleNamespace(status="auto_send_failed")))

    assert not p2.succeeded(weekly.JOB_ID, report)
    assert p2.succeeded(weekly.JOB_ID, SimpleNamespace(posts=report.posts[:1]))
    assert p2.why_not_done(weekly.JOB_ID, report) == p2.UNSENT


@pytest.mark.parametrize("result, recorded", [
    (SimpleNamespace(status=morning_brief_job.GENERATED, delivery_status="auto_send_failed"), p2.UNSENT),
    (SimpleNamespace(status="no_data", not_done_reason="stopped while waiting"), "stopped while waiting"),
    (SimpleNamespace(status="no_data", skip_reason="nothing to report"), "skipped: nothing to report"),
])
def test_what_the_ledger_records_for_a_run_that_is_not_done(tmp_path, result, recorded):
    db = tmp_path / "runs.db"
    catch_up = CatchUp(BackgroundScheduler(timezone="UTC"), RunLedger(db), succeeded=p2.succeeded, why_not=p2.why_not_done)

    catch_up._on_executed(JobExecutionEvent(EVENT_JOB_EXECUTED, JOB, "default", TUE, retval=result))

    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT detail FROM scheduler_run_errors").fetchone() == (recorded,)
        assert conn.execute("SELECT count(*) FROM scheduler_runs").fetchone() == (0,)
