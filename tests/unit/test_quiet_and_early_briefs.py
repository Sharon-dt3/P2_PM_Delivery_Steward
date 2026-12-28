"""A day with nothing to report still gets a short note, and the evening brief goes as soon as the day's work summary is saved."""

from __future__ import annotations

import threading
from datetime import datetime, timezone

import pytest
from spine.approval.proposals import APPLIED, PENDING, ProposalStore
from test_channel_brief import CHANNEL, NAME, evidence, make_config, outcomes, p1

from pm.approval import service
from pm.channelbrief.facts import EVENING, MORNING
from pm.channelbrief.tracker_section import NoTrackerBrief
from pm.jobs import channel_brief_job as job
from pm.scheduling import channel_briefs

__all__ = ["outcomes", "p1"]  # fixtures borrowed from the channel brief's own tests

DUE = datetime(2026, 9, 17, 12, 15, tzinfo=timezone.utc)  # Thursday 17:45 in Colombo; nothing in the seed's sprint moves that day
BY_ITSELF = service.ApprovalPolicy(
    approver_ids=frozenset({"lead"}), allowlisted_channel_ids=[CHANNEL], auto_approve=True, auto_approve_requires_first_human=False,
)


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("TEAMS_PUBLISHER_LOG_PATH", str(tmp_path / "log.jsonl"))
    for name in ("PM_QUIET_BRIEF", "PM_EVENING_EARLY", "PM_CHANNEL_BRIEF_LABEL", "PM_AUTO_APPROVE", "PM_BRIEF_CHAT"):
        monkeypatch.delenv(name, raising=False)


def run(db, outcomes, p1, *, kind=EVENING, policy=BY_ITSELF, moment=DUE, tracker=True, **options):
    return job.run_channel_brief_job(
        make_config(), NAME, kind, moment=moment, db_path=db, outcomes_dir=outcomes.root, directory=p1, policy=policy, tracker=tracker, **options,
    )


def proposals(db):
    store = ProposalStore(db)
    return store.list_by_status(PENDING) + store.list_by_status(APPLIED)


def test_a_day_with_nothing_to_report_posts_a_short_note_saying_the_summary_is_missing(seeded_db_path, outcomes, p1):
    result = run(seeded_db_path, outcomes, p1)

    assert result.status == job.PROPOSED_FROM_RECORD, result.detail
    assert result.message.startswith("End-of-day summary — 2026-09-17")
    assert "No work summary is available." in result.message and "**From the sample tracker**" in result.message
    proposal = ProposalStore(seeded_db_path).get(result.proposal_id)
    assert proposal.status == APPLIED and proposal.payload["source"] == "nothing_to_report"


def test_the_note_is_posted_once(seeded_db_path, outcomes, p1):
    first = run(seeded_db_path, outcomes, p1)
    again = run(seeded_db_path, outcomes, p1)

    assert again.proposal_id == first.proposal_id and len(proposals(seeded_db_path)) == 1


def test_a_morning_with_nothing_to_report_gets_a_note_too(seeded_db_path, outcomes, p1, monkeypatch):
    def nothing(*args, **kwargs):
        raise NoTrackerBrief("no sprint is running on 2026-09-17")

    monkeypatch.setattr(job, "tracker_section", nothing)

    result = run(seeded_db_path, outcomes, p1, kind=MORNING)

    assert result.message.startswith("Morning brief — 2026-09-17")
    assert "No sprint is running on 2026-09-17." in result.message


def test_a_brief_from_the_chat_alone_gets_a_note_too(seeded_db_path, outcomes, p1):
    result = run(seeded_db_path, outcomes, p1, tracker=False)

    assert result.status == job.PROPOSED_FROM_RECORD
    assert "No work summary is available." in result.message and "From the sample tracker" not in result.message


def test_nothing_is_posted_when_the_tracker_could_not_be_read(seeded_db_path, outcomes, p1, monkeypatch):
    def broken(*args, **kwargs):
        raise ConnectionError("no network")

    monkeypatch.setattr(job, "tracker_changes_section", broken)

    result = run(seeded_db_path, outcomes, p1)

    assert result.status == job.NO_DATA and result.skip_reason == "" and proposals(seeded_db_path) == []


@pytest.mark.parametrize("policy", [service.ApprovalPolicy(), None])
def test_nobody_is_asked_to_approve_an_empty_note(seeded_db_path, outcomes, p1, policy):
    result = run(seeded_db_path, outcomes, p1, policy=policy)  # a made-up late run holds its post, and so does auto-approve off

    assert result.status == job.NO_DATA and result.skip_reason.startswith("nothing to report") and proposals(seeded_db_path) == []


def test_the_note_can_be_turned_off(seeded_db_path, outcomes, p1, monkeypatch):
    monkeypatch.setenv("PM_QUIET_BRIEF", "0")

    result = run(seeded_db_path, outcomes, p1)

    assert result.status == job.NO_DATA and result.skip_reason.startswith("nothing to report") and proposals(seeded_db_path) == []


def test_a_summary_still_to_come_is_waited_for_before_any_note(seeded_db_path, outcomes, p1):
    outcomes("2026-09-16", updates=[evidence("m1", "Yesterday.")])

    held = run(seeded_db_path, outcomes, p1, hold_for_record=True)

    assert held.status == job.NO_DATA and proposals(seeded_db_path) == []


def test_looking_early_proposes_nothing_until_the_summary_is_saved(seeded_db_path, outcomes, p1):
    outcomes("2026-09-16", updates=[evidence("m1", "Yesterday.")])

    early = run(seeded_db_path, outcomes, p1, only_with_record=True)

    assert early.status == job.NO_DATA and proposals(seeded_db_path) == []
    outcomes("2026-09-17", updates=[evidence("m2", "Wrote the notes.")])
    made = run(seeded_db_path, outcomes, p1, only_with_record=True)
    assert made.status == job.PROPOSED_FROM_RECORD and "Wrote the notes." in made.message


def entries():
    return [(make_config(), NAME)]


class Looked:
    """Stands in for the brief job: says what it was asked, and answers with the given status."""

    def __init__(self, status: str = job.PROPOSED_FROM_RECORD) -> None:
        self.status, self.asked = status, []

    def __call__(self, config, name, kind, **options):
        self.asked.append((name, kind, options))
        return job.ChannelBriefResult(config.channel_id, name, kind, self.status, "x")


@pytest.mark.parametrize(("hour", "minute", "looks"), [(11, 59, 0), (12, 0, 1), (12, 14, 1), (12, 15, 0), (20, 0, 0)])
def test_it_looks_only_between_the_digest_time_and_the_briefs_own_time(monkeypatch, hour, minute, looks):
    looked = Looked()
    monkeypatch.setattr(channel_briefs, "run_channel_brief_job", looked)

    channel_briefs.send_early(entries(), set(), now=datetime(2026, 9, 17, hour, minute, tzinfo=timezone.utc), tracker=True)

    assert len(looked.asked) == looks
    assert all(asked == (NAME, EVENING, {"only_with_record": True, "tracker": True}) for asked in looked.asked)


def test_once_the_brief_is_made_that_day_is_not_looked_at_again(monkeypatch):
    looked, sent = Looked(), set()
    monkeypatch.setattr(channel_briefs, "run_channel_brief_job", looked)

    for minute in (1, 2, 3):
        channel_briefs.send_early(entries(), sent, now=datetime(2026, 9, 17, 12, minute, tzinfo=timezone.utc))
    channel_briefs.send_early(entries(), sent, now=datetime(2026, 9, 18, 12, 1, tzinfo=timezone.utc))

    assert len(looked.asked) == 2


def test_it_keeps_looking_while_there_is_no_summary_and_a_failure_does_not_stop_it(monkeypatch):
    looked, sent = Looked(job.NO_DATA), set()
    monkeypatch.setattr(channel_briefs, "run_channel_brief_job", looked)
    for minute in (1, 2):
        channel_briefs.send_early(entries(), sent, now=datetime(2026, 9, 17, 12, minute, tzinfo=timezone.utc))
    assert len(looked.asked) == 2 and sent == set()

    def broken(*args, **kwargs):
        raise ValueError("half-written record")

    monkeypatch.setattr(channel_briefs, "run_channel_brief_job", broken)
    channel_briefs.send_early(entries(), sent, now=datetime(2026, 9, 17, 12, 3, tzinfo=timezone.utc))
    assert sent == set()


def test_the_watch_ends_with_the_scheduler_and_can_be_turned_off(monkeypatch):
    stop, seen = threading.Event(), threading.Event()
    monkeypatch.setattr(channel_briefs, "send_early", lambda entries, sent, *, now, **options: seen.set())

    thread = channel_briefs.watch_for_summaries(entries(), every=0.01, stop=stop)
    assert seen.wait(5)
    stop.set()
    thread.join(5)
    assert not thread.is_alive()

    assert channel_briefs.watch_for_summaries([], every=0.01, stop=stop) is None
    monkeypatch.setenv("PM_EVENING_EARLY", "0")
    assert channel_briefs.watch_for_summaries(entries(), every=0.01, stop=stop) is None


def test_sent_early_and_then_run_at_its_own_time_is_one_post(seeded_db_path, outcomes, p1):
    outcomes("2026-09-17", updates=[evidence("m1", "Wrote the notes.")])

    early = run(seeded_db_path, outcomes, p1, only_with_record=True)
    on_time = run(seeded_db_path, outcomes, p1, hold_for_record=True)

    assert early.status == on_time.status == job.PROPOSED_FROM_RECORD  # so the scheduled run is noted as done
    assert on_time.proposal_id == early.proposal_id and "already exists" in on_time.delivery_detail
    assert len(proposals(seeded_db_path)) == 1
