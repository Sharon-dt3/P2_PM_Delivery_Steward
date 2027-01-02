#!/usr/bin/env python3
"""Start P2's schedule, or run the morning brief once at a chosen moment.

  (no flags)          run the scheduler: the morning brief and the end-of-day
                      snapshot fire at their configured local times on working
                      days, until you press Ctrl-C
  --once [--at TIME]  run the morning job once now, or as if it were TIME (read
                      in the project's own timezone, e.g. 2026-09-16T08:00) --
                      the clock override. Leaves a pending proposal to approve
  --once --job all    a full cycle: every job the schedule would have run by now (given the same flags), once, then exit.
                      A job whose time has not come today waits, so no half-day report is made. Where the output goes is decided by --mode (log-only, or live to Teams)
  --print-schedule    show what would run and when, and start nothing
  --tracker-only      post what comes from the tracker (tracker delta, gap detection, weekly draft) to the named channels; a brief is scheduled only when
                      the tracker is in it, and nothing is proposed from the channel's chat. For a second P2 that reads another tracker beside the first
  --tracker-morning   the morning brief of each channel reports the tracker (the work items of the sprint running that day) before the chat. With
                      --tracker-only this is what gives the second P2 a morning brief at all
  --tracker-evening   the end-of-day summary of each channel reports what changed in the tracker that day, before the chat. It replaces the separate
                      tracker-delta post, which is then not scheduled
  --mode log-only|live  the one switch DEB uses: log-only sends nothing to Teams
  --instance FOLDER   one project's own P2: its own settings and data in FOLDER, the sign-ins from the main .env (pm.instance)

The job only PROPOSES the brief. What happens next is the approval gate: you
approve it (scripts/approve.py), or, if PM_AUTO_APPROVE=1, the system does when
it is safe. Nothing reaches Teams unless TEAMS_PUBLISHER_MODE=power_automate;
the default is the log-only publisher. See .env.example.

When the scheduler starts it makes up the latest run each job missed while it was stopped (docs/catch_up.md): the first start only begins watching,
and a late run posts by the same rules as one on time. --no-catch-up turns that off.

--gateway scripted writes the brief from the facts instantly with no model (a
demo of the plumbing); --gateway llm (default) uses the model set by
LLM_PROVIDER, and on a laptop's local model takes about 15 minutes.

Usage:
    uv run python scripts/run_scheduler.py --once --at 2026-09-16T08:00 --gateway scripted
    uv run python scripts/run_scheduler.py --print-schedule
    uv run python scripts/run_scheduler.py
"""

from __future__ import annotations

import argparse
import os
import sys
import time as _time
from datetime import datetime, timezone
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_P1_REPO_ROOT = _REPO_ROOT.parent / "P3_Agents"
for _path in (_REPO_ROOT / "src", _P1_REPO_ROOT / "src", _REPO_ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))


from pm.approval.settings import describe_settings
from pm.channelbrief.facts import EVENING, MORNING
from pm.channelbrief.tracker_section import ENV_ENABLED as ENV_MORNING_FROM_TRACKER
from pm.channelbrief.tracker_section import (
    ENV_EVENING_ENABLED as ENV_EVENING_FROM_TRACKER,
)
from pm.instance import InstanceRefused, entered
from pm.jobs.end_of_day_job import run_end_of_day_job
from pm.jobs.morning_brief_job import run_morning_brief_job
from pm.scheduling import catch_up as catch_up_on_startup
from pm.scheduling import chat_changes, risk_agent, risk_gaps, tracker_delta
from pm.scheduling import weekly_report as weekly
from pm.scheduling.channel_briefs import (
    add_batch_jobs,
    add_brief_jobs,
    add_channel_brief_jobs,
    channel_entries,
    stop_waiting,
    watch_for_summaries,
)
from pm.scheduling.clock import (
    parse_at,
)
from pm.scheduling.config import (
    ProjectScheduleConfig,
    default_project_schedule_config,
)
from pm.scheduling.full_cycle import run_full_cycle
from pm.scheduling.scheduler import build_scheduler
from pm.standard_interface import (
    HEARTBEAT_SECONDS,
    MODES,
    Heartbeat,
    apply_mode,
    live_mode_problem,
    scheduler_is_working,
)
from pm.storage.db import DEFAULT_DB_PATH

ENV_TRACKER_ONLY = "PM_TRACKER_ONLY"


class _ScriptedBoth:
    """The scripted stand-in for the brief and for the end-of-day summary, told apart by their prompts."""

    def __init__(self) -> None:
        from pm.eval.pm12_cases import ScriptedGateway
        from pm.reporting.scripted_summary import ScriptedSummaryGateway

        self.brief, self.summary = ScriptedGateway(), ScriptedSummaryGateway()

    def generate(self, prompt: str, **kwargs):
        return (self.summary if "end-of-day summary" in prompt else self.brief).generate(prompt, **kwargs)


def _gateway(kind: str):
    if kind == "scripted":
        return _ScriptedBoth()
    from spine.llm.gateway import LLMGateway

    return LLMGateway()


def _print_schedule(scheduler, config: ProjectScheduleConfig) -> None:
    now = datetime.now(timezone.utc)
    print(f"Project {config.channel_id} ({config.timezone}); working days: {', '.join(config.working_days)}")
    for job in scheduler.get_jobs():
        kind = "morning_brief" if "morning_brief" in job.id else "end_of_day"
        at = config.morning_brief_time if kind == "morning_brief" else config.end_of_day_time
        nxt = job.trigger.get_next_fire_time(None, now)
        print(f"  {kind:14} at {at.strftime('%H:%M')} {config.timezone}  next: {nxt.isoformat() if nxt else 'never'}")
    for line in describe_settings():
        print(f"  {line}")


def _weekly_gateway(kind: str):
    if kind == "none":
        return None
    if kind == "scripted":
        from pm.reporting.scripted_weekly import ScriptedWeeklyGateway

        return ScriptedWeeklyGateway()
    from spine.llm.gateway import LLMGateway

    return LLMGateway()


def _print_weekly(scheduler, schedule) -> None:
    job = scheduler.get_job(weekly.JOB_ID)
    nxt = job.trigger.get_next_fire_time(None, datetime.now(timezone.utc)) if job else None
    print(f"  weekly_report    at {schedule.day} {schedule.at.strftime('%H:%M')} {schedule.timezone}  next: {nxt.isoformat() if nxt else 'never'}  (a draft to read, and posted to the channels like a brief)")


def _print_risk_gaps(scheduler, config) -> None:
    if config is None:
        return
    job = scheduler.get_job(risk_gaps.JOB_ID)
    nxt = job.trigger.get_next_fire_time(None, datetime.now(timezone.utc)) if job else None
    print(f"  risk_gaps      at {risk_gaps.run_time(config).strftime('%H:%M')} {config.timezone}  next: {nxt.isoformat() if nxt else 'never'}  (proposals only; a person decides each)")


def _print_tracker_delta(scheduler, entries) -> None:
    now = datetime.now(timezone.utc)
    for channel_config, name in entries:
        job = scheduler.get_job(tracker_delta.job_id(channel_config))
        nxt = job.trigger.get_next_fire_time(None, now) if job else None
        print(f"  tracker_delta  {name}: at {tracker_delta.delta_time(channel_config).strftime('%H:%M')} {channel_config.timezone}  next: {nxt.isoformat() if nxt else 'never'}  (posts only when something changed)")


def _tracker_only_problem(args, channels: list[str]) -> str | None:
    """Why --tracker-only cannot work with the rest of what was asked, or None. Each of these would otherwise schedule something else without saying so."""
    if not args.tracker_only:
        return None
    if not channels:
        return "--tracker-only needs --channel-briefs (or PM_CHANNEL_BRIEFS): they say where its posts go. Nothing was started."
    if args.with_sample_project:
        return "--tracker-only and --with-sample-project cannot be used together. Nothing was started."
    if args.once and args.job in ("morning", "end-of-day"):
        return f"--tracker-only runs no single {args.job} job: use --once --job all, or --job weekly. Nothing was started."
    return None


def _print_channels(scheduler, entries, *, tracker_only: bool, tracker_morning: bool, tracker_evening: bool) -> None:
    if not tracker_only:
        _print_channel_briefs(scheduler, entries)
        if tracker_morning:
            print("  the morning brief reports the tracker first, then the chat")
        if tracker_evening:
            print("  the end-of-day summary reports the day's tracker changes first, then the chat")
        return
    now = datetime.now(timezone.utc)
    for channel_config, name in entries:
        print(f"Channel {name} ({channel_config.timezone}); working days: {', '.join(channel_config.working_days)}")
        label = channel_config.message_label.strip()
        chat = ("tracker and risk batches are proposed from this channel's chat once a day, after P1's record (nothing is posted for them)"
                if os.environ.get("PM_TRACKER_ONLY_BATCHES", "") == "1" else "nothing is proposed from this channel's chat")
        print(f"  tracker only: {chat}" + (f"; posts are labelled {label}" if label else ""))
        for kind, at in ((MORNING, channel_config.morning_brief_time), (EVENING, channel_config.end_of_day_time)):
            job = scheduler.get_job(f"pm:channel_{kind}:{channel_config.channel_id}")
            if job is not None:
                nxt = job.trigger.get_next_fire_time(None, now)
                print(f"  channel_{kind:8} at {at.strftime('%H:%M')} {channel_config.timezone}  next: {nxt.isoformat() if nxt else 'never'}  (the tracker, then the chat)")
    for line in describe_settings():
        print(f"  {line}")


def _print_channel_briefs(scheduler, entries) -> None:
    """The real-channel briefs: each channel's own timezone, and the next time each job fires."""
    now = datetime.now(timezone.utc)
    for channel_config, name in entries:
        print(f"Channel {name} ({channel_config.timezone}); working days: {', '.join(channel_config.working_days)}")
        for kind, at in (("morning", channel_config.morning_brief_time), ("evening", channel_config.end_of_day_time)):
            job = scheduler.get_job(f"pm:channel_{kind}:{channel_config.channel_id}")
            nxt = job.trigger.get_next_fire_time(None, now) if job else None
            print(f"  channel_{kind:8} at {at.strftime('%H:%M')} {channel_config.timezone}  next: {nxt.isoformat() if nxt else 'never'}")
    if entries:
        for line in describe_settings():
            print(f"  {line}")


def _run_one_job(args, config: ProjectScheduleConfig, moment: datetime, channels: list[str]) -> int:
    """`--once`: run the one chosen job now and exit."""
    if args.job == "weekly":
        report = weekly.run_weekly_report_scheduled(db_path=args.db, timezone_name=weekly.weekly_schedule().timezone, gateway=_weekly_gateway(args.weekly_gateway),
                                                    moment=moment, channels=channel_entries(channels))
        print("weekly report: " + ("not made (see the log)" if report is None else
              f"{'proposed' if report.created else 'already proposed'} {report.proposal_id}" if report.proposal_id else f"not offered: {len(report.problems)} problem(s)"))
        for post in () if report is None else report.posts:
            print(f"  {post.channel}: {post.status}: {post.detail}")
        return 0 if report is not None else 1
    if args.job == "end-of-day":
        summary_result = run_end_of_day_job(config, _gateway(args.gateway), moment=moment, db_path=args.db)
        print(f"{summary_result.status}: {summary_result.detail}")
        if summary_result.summary is not None:
            print(f"morning snapshot: {summary_result.morning_source}")
            print(f"delivery: {summary_result.delivery_status}: {summary_result.delivery_detail}")
            if summary_result.proposal_id:
                print(f"proposal: {summary_result.proposal_id}")
                print("next:     uv run python scripts/approve.py list")
        return 0
    result = run_morning_brief_job(config, _gateway(args.gateway), moment=moment, db_path=args.db)
    print(f"{result.status}: {result.detail}")
    if result.brief is not None:
        print(f"delivery: {result.delivery_status}: {result.delivery_detail}")
        if result.proposal_id:
            print(f"proposal: {result.proposal_id}")
            print("next:     uv run python scripts/approve.py list")
    return 0


def main(argv: list[str] | None = None, *, block: bool = True) -> int:
    try:
        instance = entered(argv)  # before the options below are read: their defaults come from an instance's settings
    except InstanceRefused as error:
        print(f"{error}. Nothing was started.")
        return 2
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], parents=[instance])
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH))
    parser.add_argument("--gateway", choices=["llm", "scripted"], default="llm")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="run one job once and exit (the morning brief unless --job says otherwise)")
    mode.add_argument("--print-schedule", action="store_true", help="show the schedule and exit")
    parser.add_argument("--at", help="with --once: act as if it were this time, in the project's timezone")
    parser.add_argument("--job", choices=["morning", "end-of-day", "weekly", "all"], default="morning",
                        help="with --once: which job to run, or all = a full cycle: every job the schedule above would have run by now, once; a job not yet due today waits")
    parser.add_argument("--channel-briefs", default=os.environ.get("PM_CHANNEL_BRIEFS", ""), metavar="NAMES",
                        help="comma-separated real channels (P1 display names or ids) to make morning and evening briefs for, from P1's real "
                             "records (default: PM_CHANNEL_BRIEFS). Given, the seeded sample project is NOT scheduled unless --with-sample-project")
    parser.add_argument("--with-sample-project", action="store_true", help="with --channel-briefs: also schedule the seeded sample project's jobs")
    parser.add_argument("--tracker-only", action="store_true", default=os.environ.get(ENV_TRACKER_ONLY, "") == "1",
                        help="with --channel-briefs: propose nothing from the chat and schedule only what is built from the tracker (--tracker-delta, --risk-gaps, "
                             "--weekly-report, and a brief with --tracker-morning or --tracker-evening). The channels say where those go (default: PM_TRACKER_ONLY=1)")
    parser.add_argument("--tracker-morning", action="store_true", default=os.environ.get(ENV_MORNING_FROM_TRACKER, "") == "1",
                        help="with --channel-briefs: put what the tracker says about the running sprint in each channel's morning brief, before what the chat "
                             "says (default: PM_MORNING_FROM_TRACKER=1; PM_MORNING_BRIEF_PROJECTS narrows it)")
    parser.add_argument("--tracker-evening", action="store_true", default=os.environ.get(ENV_EVENING_FROM_TRACKER, "") == "1",
                        help="with --channel-briefs: put what changed in the tracker that day in each channel's end-of-day summary, before what the chat says; the "
                             "separate tracker-delta post is then not scheduled (default: PM_EVENING_FROM_TRACKER=1)")
    parser.add_argument("--weekly-report", action="store_true", default=weekly.enabled(),
                        help="also make the weekly status report once a week (PM_WEEKLY_REPORT_AT, default Fri 18:00 Asia/Colombo) and offer it as a draft proposal; "
                             "it is also posted to each --channel-briefs channel like a brief, by itself under auto-approve (default: PM_WEEKLY_REPORT=1)")
    parser.add_argument("--weekly-gateway", choices=["llm", "scripted", "none"], default="llm",
                        help="who writes the weekly report's narrative: the model set by the environment, a stand-in, or nobody")
    parser.add_argument("--tracker-delta", action="store_true", default=tracker_delta.enabled(),
                        help="with --channel-briefs: also post what changed in the tracker today to each channel, a few minutes after its evening summary; a day "
                             "with no change posts nothing (default: PM_TRACKER_DELTA=1)")
    parser.add_argument("--risk-gaps", action="store_true", default=risk_gaps.enabled(),
                        help="with --channel-briefs: once a day, propose a risk-log entry (an approval card) for each blocker that has none and has been blocked longer than "
                             "the configured threshold; nothing is written until a person approves (default: PM_RISK_GAPS=1)")
    parser.add_argument("--risk-agent", action="store_true", default=risk_agent.enabled(),
                        help="with --channel-briefs: once a day, a model judges each open risk-log entry and writes down what it would do (observe-only: nothing is "
                             "posted or proposed; default: PM_RISK_AGENT=1)")
    parser.add_argument("--risk-gaps-gateway", choices=["llm", "scripted"], default="llm",
                        help="who phrases those proposals: the model set by the environment, or the facts in plain order")
    parser.add_argument("--no-catch-up", action="store_true",
                        help="do not make up the jobs that were due while the scheduler was stopped (default: make up each job's latest missed run, up to "
                             "PM_CATCH_UP_HOURS back, default 72; a late run posts by the same rules as one on time)")
    parser.add_argument("--mode", choices=sorted(MODES),
                        help="log-only (nothing reaches Teams) or live (needs POWER_AUTOMATE_FLOW_URL, or it refuses to start); sets TEAMS_PUBLISHER_MODE for this run and wins over .env "
                             "(default: whatever TEAMS_PUBLISHER_MODE says)")
    args = parser.parse_args(argv)
    problem = None if args.print_schedule else live_mode_problem(args.mode)
    if problem:
        print(problem)
        return 2
    apply_mode(args.mode)
    channels = [c.strip() for c in args.channel_briefs.split(",") if c.strip()]
    problem = _tracker_only_problem(args, channels)
    if problem:
        print(problem)
        return 2

    config = default_project_schedule_config()

    if args.once:
        try:
            moment = parse_at(args.at, config.timezone) if args.at else datetime.now(timezone.utc)
        except ValueError:
            print(f"--at must look like 2026-09-16T08:00 (read in {config.timezone}); got {args.at!r}")
            return 2
        if args.job != "all":
            return _run_one_job(args, config, moment, channels)

    sample = args.with_sample_project or not channels
    scheduler = build_scheduler([config] if sample else [], _gateway(args.gateway), db_path=args.db)
    if args.tracker_only:
        entries = channel_entries(channels)
        # a brief carries the chat too, but no brief proposes anything from the chat here; PM_TRACKER_ONLY_BATCHES=1 adds one job a day that does
        for kind, wanted in ((MORNING, args.tracker_morning), (EVENING, args.tracker_evening)):
            if wanted:
                add_brief_jobs(scheduler, entries, kind, db_path=args.db, tracker=True, batches=False)
        if os.environ.get("PM_TRACKER_ONLY_BATCHES", "") == "1":  # the operator wants this P2 to propose the batches too (see add_batch_jobs)
            add_batch_jobs(scheduler, entries, db_path=args.db)
    else:
        entries = add_channel_brief_jobs(
            scheduler, channels, db_path=args.db, morning_tracker=args.tracker_morning, evening_tracker=args.tracker_evening,
        ) if channels else []
    if (args.tracker_morning or args.tracker_evening) and not channels:
        print("--tracker-morning and --tracker-evening need --channel-briefs: they go into the briefs of those channels. Nothing was scheduled for them.")
    delta_wanted = args.tracker_delta and not args.tracker_evening  # the evening summary carries the day's changes: one evening message, not two
    delta_entries = tracker_delta.add_tracker_delta_jobs(scheduler, entries, _gateway(args.gateway), db_path=args.db) if delta_wanted and entries else []
    if args.tracker_delta and args.tracker_evening:
        print("--tracker-delta: the end-of-day summary carries the day's tracker changes, so no separate post is scheduled.")
    if args.tracker_delta and not entries:
        print("--tracker-delta needs --channel-briefs: it posts to the channels the briefs run for. Nothing was scheduled for it.")
    gap_config = risk_gaps.add_risk_gap_job(scheduler, entries, db_path=args.db, gateway_kind=args.risk_gaps_gateway) if args.risk_gaps else None
    if args.risk_gaps and gap_config is None:
        print("--risk-gaps needs --channel-briefs: it runs on the first channel's calendar. Nothing was scheduled for it.")
    agent_config = risk_agent.add_risk_agent_job(scheduler, entries, db_path=args.db) if args.risk_agent else None
    if args.risk_agent and agent_config is None:
        print("--risk-agent needs --channel-briefs: it runs on the first channel's calendar. Nothing was scheduled for it.")
    weekly_schedule = weekly.add_weekly_report_job(scheduler, db_path=args.db, gateway=_weekly_gateway(args.weekly_gateway), entries=entries) if args.weekly_report else None
    if args.print_schedule:
        if sample:
            _print_schedule(scheduler, config)
        _print_channels(scheduler, entries, tracker_only=args.tracker_only, tracker_morning=args.tracker_morning, tracker_evening=args.tracker_evening)
        _print_tracker_delta(scheduler, delta_entries)
        _print_risk_gaps(scheduler, gap_config)
        if weekly_schedule:
            _print_weekly(scheduler, weekly_schedule)
        return 0

    if args.once:
        try:
            ledger = None if args.no_catch_up else catch_up_on_startup.ledger_for(args.db)  # a run made now is not made up again at the next start
        except ValueError as error:
            print(error)
            return 2
        return _print_cycle(run_full_cycle(scheduler, moment, ledger=ledger))

    catch_up = None if args.no_catch_up else catch_up_on_startup.enable(scheduler, args.db)  # records every run that finishes; queues the ones that were missed
    heartbeat = Heartbeat.default()
    scheduler.start()
    heartbeat.beat()
    print("Scheduler running. Ctrl-C to stop.")
    _print_catch_up(catch_up)
    if sample:
        _print_schedule(scheduler, config)
    _print_channels(scheduler, entries, tracker_only=args.tracker_only, tracker_morning=args.tracker_morning, tracker_evening=args.tracker_evening)
    _print_tracker_delta(scheduler, delta_entries)
    _print_risk_gaps(scheduler, gap_config)
    if weekly_schedule:
        _print_weekly(scheduler, weekly_schedule)
    if not block:
        scheduler.shutdown(wait=False)
        heartbeat.remove()
        return 0
    if not args.tracker_only or args.tracker_evening:  # the same channels and options as the evening brief's own job, from the digest time on
        options = {"tracker": True} if args.tracker_evening else {}
        if watch_for_summaries(entries, db_path=args.db, **options, **({"batches": False} if args.tracker_only else {})):
            print("The evening brief is made as soon as the day's work summary is saved; its own time is the backstop (PM_EVENING_EARLY=0 turns this off).")
    changes = chat_changes.start(entries, db_path=args.db)
    if changes and chat_changes.enabled():
        print(f"Ticket changes asked for in the channel are made at once, in: {os.environ.get(chat_changes.ENV_PROJECTS)}.")
    if changes and chat_changes.challenges_on():
        print("A reply that disputes a posted brief is checked against the tracker and risk log and answered in its thread.")
    try:
        while True:
            _time.sleep(HEARTBEAT_SECONDS)
            if scheduler_is_working(scheduler):
                heartbeat.beat()
    except KeyboardInterrupt:
        print("Stopping.")
    finally:
        if changes:
            changes.set()
        stop_waiting()  # an evening brief waiting for P1's record gives up now, or the process would stay until its wait ended
        scheduler.shutdown(wait=False)
        heartbeat.remove()
    return 0


def _print_cycle(outcomes) -> int:
    for outcome in outcomes:
        print(outcome.line())
    failed = sum(not outcome.ok for outcome in outcomes)
    waiting = sum(outcome.ok and not outcome.due for outcome in outcomes)
    ran = len(outcomes) - failed - waiting
    print(f"Full cycle: {ran} ran, {waiting} not due yet." + (f" {failed} failed (see above)." if failed else ""))
    return 1 if failed else 0


def _print_catch_up(report) -> None:
    if report is None or not report.enabled:
        print("Catch-up on startup: off.")
        return
    if report.just_armed:
        print("Catch-up on startup: armed now. From here on, a job missed while this is stopped is made up at the next start.")
    for item in report.items:
        held = " (late)" if item.late else ""
        print(f"Catch-up: making up {item.job_id}, scheduled for {item.scheduled_for.isoformat()}{held}")
    if not report.items and not report.just_armed:
        print("Catch-up on startup: nothing was missed.")
    if report.tick is not None:
        print(f"Catch-up while running: every {report.tick.total_seconds() / 60:g} minutes it makes up a run it slept through (PM_CATCH_UP_TICK_MINUTES=0 turns this off).")


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv()
    raise SystemExit(main())
