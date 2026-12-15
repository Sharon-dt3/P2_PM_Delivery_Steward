"""The weekly status report is also posted to the channels, like a brief.

The draft proposal (`weekly_status_report`) stays: a person reads it and saves or rejects it, and nothing sends it. Each channel the job is given also gets the
same report as a message (`weekly_report_publish`), one per channel per week, through the routine the briefs use. So the rules are the briefs' rules: auto-approve
posts it when a person has approved one for the channel before and grounding dropped nothing; the kill switch and the allowlist hold it; a late run is put up for
a person and never posts itself.
"""

from __future__ import annotations

import json
from datetime import datetime, time, timezone

import pytest
from p1.adapters.teams_publisher_mock import LogPublisher
from spine.approval.proposals import APPLIED, PENDING, ProposalStore

from pm.approval import service
from pm.approval.audit import AUTO_APPROVER
from pm.approval.proposals import (
    BRIEF_PROPOSAL_TYPE,
    WEEKLY_PUBLISH_PROPOSAL_TYPE,
    WEEKLY_REPORT_PROPOSAL_TYPE,
    format_weekly_message,
)
from pm.jobs import weekly_report_job as job
from pm.scheduling import catch_up
from pm.scheduling import weekly_report as weekly
from pm.scheduling.config import ProjectScheduleConfig

TZ = "Asia/Colombo"
FRIDAY = datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)
CHANNEL_A = "19:first-channel@thread.tacv2"
CHANNEL_B = "19:second-channel@thread.tacv2"


def config(channel: str, label: str = "") -> ProjectScheduleConfig:
    return ProjectScheduleConfig(
        channel_id=channel, timezone=TZ, working_days=["Mon", "Tue", "Wed", "Thu", "Fri"], morning_brief_time=time(8, 0), end_of_day_time=time(17, 45),
        message_label=label,
    )


CHANNELS = ((config(CHANNEL_A), "first"), (config(CHANNEL_B), "second"))


def policy(**over) -> service.ApprovalPolicy:
    base = {"approver_ids": frozenset({"sharon"}), "auto_approve": True, "allowlisted_channel_ids": [CHANNEL_A, CHANNEL_B]}
    return service.ApprovalPolicy(**{**base, **over})


def a_person_approved_a_brief_for(db, channel: str) -> None:
    """The first-approval rule: auto-approve waits until a person has approved a message for the channel."""
    store = ProposalStore(db)
    brief = store.create(
        type=BRIEF_PROPOSAL_TYPE, payload={"target_channel": channel, "local_date": "2026-09-11", "content": "A brief."}, original_model_output={},
        source_refs=[], idempotency_key=f"earlier:{channel}",
    )
    store.approve(brief.id, approver_id="sharon")
    store.apply(brief.id)
    assert store.get(brief.id).status == APPLIED


def make(db, tmp_path, *, channels=CHANNELS, **kw):
    log = LogPublisher(tmp_path / "out.jsonl")
    made = job.run_weekly_report_job(FRIDAY, db_path=db, timezone_name=TZ, channels=channels, publisher=kw.pop("publisher", log), policy=kw.pop("policy", policy()), **kw)
    return made, log


def posted(log: LogPublisher) -> list[dict]:
    return log.read_log()


# --- the message ------------------------------------------------------------------------------------------------------------------------------


def test_the_posted_text_drops_the_line_that_says_it_is_never_sent_and_keeps_every_figure():
    report = "Weekly status report, week ending 2026-09-18 (a draft for a person to read; it is never sent).\nEvery figure is computed.\n\n## Velocity\n- Completed this week: 4."

    message = format_weekly_message("[Jira] ", "2026-09-18", report)

    assert message.startswith("[Jira] Weekly status report — 2026-09-18\n\nEvery figure is computed.")
    assert "never sent" not in message and message.endswith("- Completed this week: 4.")


def test_a_report_that_does_not_start_with_the_draft_line_is_posted_whole():
    message = format_weekly_message("", "2026-09-18", "## Velocity\n- Completed this week: 4.")

    assert message == "Weekly status report — 2026-09-18\n\n## Velocity\n- Completed this week: 4."


# --- the proposals ----------------------------------------------------------------------------------------------------------------------------


def test_each_channel_gets_one_message_proposal_and_the_draft_stays(seeded_db_path, tmp_path):
    made, log = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())  # auto-approve off: nothing posts, everything waits

    store = ProposalStore(seeded_db_path)
    assert store.get(made.proposal_id).type == WEEKLY_REPORT_PROPOSAL_TYPE  # the draft a person reads is still made
    assert [p.channel for p in made.posts] == ["first", "second"] and {p.status for p in made.posts} == {"proposed"}
    messages = [store.get(p.proposal_id) for p in made.posts]
    assert {m.type for m in messages} == {WEEKLY_PUBLISH_PROPOSAL_TYPE} and {m.payload["target_channel"] for m in messages} == {CHANNEL_A, CHANNEL_B}
    assert all(m.status == PENDING and "never sent" not in m.payload["content"] for m in messages) and posted(log) == []


def test_running_the_job_twice_makes_each_message_once(seeded_db_path, tmp_path):
    first, _ = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())
    again, _ = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())

    assert [p.proposal_id for p in first.posts] == [p.proposal_id for p in again.posts]
    assert {p.status for p in again.posts} == {"already_proposed"}


def test_the_same_report_text_goes_to_every_channel(seeded_db_path, tmp_path):
    made, _ = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())

    store = ProposalStore(seeded_db_path)
    body = {store.get(p.proposal_id).payload["content"].split("\n\n", 1)[1] for p in made.posts}
    assert len(body) == 1 and body.pop() in made.text


def test_the_channel_label_leads_the_title(seeded_db_path, tmp_path):
    made, _ = make(seeded_db_path, tmp_path, channels=((config(CHANNEL_A, "[Azure DevOps] "), "first"),), policy=service.ApprovalPolicy())

    content = ProposalStore(seeded_db_path).get(made.posts[0].proposal_id).payload["content"]
    assert content.startswith("[Azure DevOps] Weekly status report — 2026-09-18")


# --- posting by itself, under the briefs' rules -----------------------------------------------------------------------------------------------


def test_with_auto_approve_on_and_a_person_having_approved_before_it_posts_to_each_channel_by_itself(seeded_db_path, tmp_path):
    for channel in (CHANNEL_A, CHANNEL_B):
        a_person_approved_a_brief_for(seeded_db_path, channel)

    made, log = make(seeded_db_path, tmp_path)

    assert {p.status for p in made.posts} == {"auto_sent"}
    assert sorted(entry["target"] for entry in posted(log)) == [CHANNEL_A, CHANNEL_B]
    store = ProposalStore(seeded_db_path)
    assert {store.get(p.proposal_id).approver_id for p in made.posts} == {AUTO_APPROVER}


def test_it_waits_for_a_person_when_none_has_approved_a_message_for_the_channel(seeded_db_path, tmp_path):
    made, log = make(seeded_db_path, tmp_path)

    assert {p.status for p in made.posts} == {"proposed"} and all("waiting for a person" in p.detail for p in made.posts) and posted(log) == []


def test_it_waits_for_a_person_when_grounding_dropped_a_line_of_the_narrative(seeded_db_path, tmp_path, monkeypatch):
    for channel in (CHANNEL_A, CHANNEL_B):
        a_person_approved_a_brief_for(seeded_db_path, channel)
    dropped = [{"reason": "unsupported number", "detail": "7", "text": "Velocity doubled."}]
    monkeypatch.setattr(job, "generate_narrative", lambda facts, gateway: job.Narrative(dropped=dropped))

    made, log = make(seeded_db_path, tmp_path, gateway=object())

    assert {p.status for p in made.posts} == {"proposed"} and all("grounding dropped 1 line" in p.detail for p in made.posts) and posted(log) == []


def test_the_kill_switch_holds_the_post(seeded_db_path, tmp_path, monkeypatch):
    flag = tmp_path / "kill"
    flag.write_text("pressed")
    monkeypatch.setenv("DEB_KILL_SWITCH_FILE", str(flag))
    for channel in (CHANNEL_A, CHANNEL_B):
        a_person_approved_a_brief_for(seeded_db_path, channel)

    made, log = make(seeded_db_path, tmp_path)

    assert posted(log) == [] and not any(p.status == "auto_sent" for p in made.posts)


def test_a_real_publisher_is_held_to_the_allowlist(seeded_db_path, tmp_path):
    class RealPublisher:
        def post_channel_message(self, channel_id, content):
            raise AssertionError("must not be reached")

    for channel in (CHANNEL_A, CHANNEL_B):
        a_person_approved_a_brief_for(seeded_db_path, channel)

    made, _ = make(seeded_db_path, tmp_path, publisher=RealPublisher(), policy=policy(allowlisted_channel_ids=["19:someone-else@thread.tacv2"]))

    assert {p.status for p in made.posts} == {"proposed"} and all("allowlist" in p.detail for p in made.posts)


def test_a_report_that_does_not_recompute_is_posted_nowhere(seeded_db_path, tmp_path, monkeypatch):
    monkeypatch.setattr(job, "check_report", lambda *a, **k: ["completed_this_week: the report states 4 but the snapshots give 3"])

    made, log = make(seeded_db_path, tmp_path)

    assert made.posts == () and made.proposal_id is None and posted(log) == [] and ProposalStore(seeded_db_path).list_by_status(PENDING) == []


def test_one_channel_failing_does_not_stop_the_other_or_lose_the_draft(seeded_db_path, tmp_path, monkeypatch):
    real = job.propose_weekly_report_post

    def flaky(text, config, **kw):
        if config.channel_id == CHANNEL_A:
            raise RuntimeError("boom")
        return real(text, config, **kw)

    monkeypatch.setattr(job, "propose_weekly_report_post", flaky)

    made, _ = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())

    first, second = made.posts
    assert first.status == "failed" and "boom" in first.detail and second.status == "proposed" and made.proposal_id is not None


def test_a_person_can_reject_a_waiting_message_and_nothing_is_posted(seeded_db_path, tmp_path):
    made, log = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())

    result = service.reject(made.posts[0].proposal_id, approver_id="sharon", policy=policy(), db_path=seeded_db_path)

    assert result.outcome == service.REJECTED_OUTCOME and posted(log) == []


def test_a_person_approving_a_waiting_message_posts_it_as_proposed(seeded_db_path, tmp_path):
    made, log = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())
    proposal_id = made.posts[0].proposal_id

    result = service.approve_and_send(proposal_id, approver_id="sharon", publisher=log, policy=policy(), db_path=seeded_db_path)

    (entry,) = posted(log)
    assert result.outcome == service.SENT and entry["content"] == ProposalStore(seeded_db_path).get(proposal_id).payload["content"]


def test_the_waiting_message_has_a_card_title_that_says_what_it_is(seeded_db_path, tmp_path):
    from pm.approval import cards

    made, _ = make(seeded_db_path, tmp_path, policy=service.ApprovalPolicy())

    pending = [p for p in service.list_pending_approvals(db_path=seeded_db_path) if p.proposal_id == made.posts[0].proposal_id]
    assert pending and pending[0].summary.startswith("Weekly status report for the week ending 2026-09-18 to ")
    assert "Weekly status report awaiting approval" in json.dumps(cards.pending_brief_card(pending[0]))


# --- the schedule and the catch-up ------------------------------------------------------------------------------------------------------------


def test_the_scheduler_hands_the_channels_to_the_weekly_job(monkeypatch):
    class Scheduler:
        def __init__(self):
            self.jobs = []

        def add_job(self, func, trigger=None, **kw):
            self.jobs.append((func, kw))

    seen = {}
    monkeypatch.setattr(weekly, "add_scheduled_jobs", lambda scheduler, schedules, *, to_spec, job_fn, job_kwargs: seen.update(kwargs=job_kwargs(schedules[0]), fn=job_fn))

    weekly.add_weekly_report_job(Scheduler(), db_path="x.db", entries=CHANNELS)

    assert seen["fn"] is weekly.run_weekly_report_scheduled and seen["kwargs"]["channels"] == CHANNELS


def test_a_weekly_report_made_up_late_is_put_up_for_a_person_and_never_posts_itself():
    held = catch_up.hold(weekly.run_weekly_report_scheduled)

    assert held is not None and held["policy"].auto_approve is False


def test_the_scheduled_run_posts_through_the_job(seeded_db_path, tmp_path):
    log = LogPublisher(tmp_path / "out.jsonl")
    for channel in (CHANNEL_A, CHANNEL_B):
        a_person_approved_a_brief_for(seeded_db_path, channel)

    made = weekly.run_weekly_report_scheduled(db_path=seeded_db_path, timezone_name=TZ, moment=FRIDAY, channels=CHANNELS, publisher=log, policy=policy())

    assert made is not None and {p.status for p in made.posts} == {"auto_sent"} and len(posted(log)) == 2
