"""Each job in a full cycle, one by one, in LIVE mode (`--mode live`, the real Power Automate publisher).

Nothing here reaches Teams. The real publisher posts to a small local stand-in for the flow, which
records every request, so each test sees exactly what would have gone out. Auto-approve is on, so a
job's proposal is approved and sent through the real publisher, end to end. Only temporary files are
used: no live database, outcomes folder or channel config.
"""

from __future__ import annotations

import importlib.util
import json
import threading
from datetime import datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore
from test_channel_brief import (  # noqa: F401 - fixtures
    CHANNEL,
    CONFIG_YAML,
    NAME,
    SHARON,
    evidence,
    outcomes,
    p1,
)

from pm.approval.proposals import WEEKLY_REPORT_PROPOSAL_TYPE
from pm.approval.service import ApprovalPolicy
from pm.eval.pm12_cases import ScriptedGateway
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.reporting.scripted_weekly import ScriptedWeeklyGateway
from pm.scheduling import risk_gaps, tracker_delta
from pm.scheduling import weekly_report as weekly
from pm.scheduling.channel_briefs import add_channel_brief_jobs
from pm.scheduling.config import default_project_schedule_config
from pm.scheduling.full_cycle import run_full_cycle
from pm.scheduling.scheduler import build_scheduler
from pm.seed.build import CHANNEL_ID as SAMPLE_CHANNEL
from pm.standard_interface import apply_mode

THURSDAY_MORNING = datetime(2026, 10, 8, 2, 30, tzinfo=timezone.utc)  # 08:00 in Colombo
THURSDAY_EVENING = datetime(2026, 10, 8, 12, 30, tzinfo=timezone.utc)
SEEDED_EVENING = datetime(2026, 9, 16, 12, 30, tzinfo=timezone.utc)  # 18:00 in Colombo, after the tracker delta at 17:50; the seed has PM-016 finished that morning
SEEDED_SPRINT = datetime(2026, 9, 18, 12, 0, tzinfo=timezone.utc)  # PM-014 and PM-015 are blocked with no risk-log entry


class FakeFlow:
    """A local stand-in for the Power Automate flow: records every request body it is sent."""

    def __init__(self) -> None:
        self.posts: list[dict] = []
        posts = self.posts

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, *_args) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self._server.server_port}/flow"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def to(self, channel: str) -> list[str]:
        return [post["content"] for post in self.posts if post["target"] == channel]


@pytest.fixture()
def flow(monkeypatch, tmp_path):
    """Live mode, as DEB sets it, with every post caught by the stand-in flow."""
    stand_in = FakeFlow()
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")  # restored afterwards; apply_mode then sets it, as `--mode live` does
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", stand_in.url)
    monkeypatch.setenv("PM_OUTCOMES_DIR", str(tmp_path / "outcomes"))
    monkeypatch.setenv("P1_DB_PATH", str(tmp_path / "p1.db"))
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "0")
    monkeypatch.delenv("PM_RISK_PROMOTION_CONFIG", raising=False)
    apply_mode("live")
    unattended = ApprovalPolicy(
        approver_ids=frozenset({"sharon.silva"}), allowlisted_channel_ids=[CHANNEL, SAMPLE_CHANNEL],
        auto_approve=True, auto_approve_requires_first_human=False,
    )
    monkeypatch.setattr("pm.jobs.proposal_flow.load_approval_policy", lambda: unattended)
    yield stand_in
    stand_in.stop()


@pytest.fixture()
def channels(tmp_path) -> Path:
    directory = tmp_path / "channels"
    directory.mkdir()
    (directory / "one.yaml").write_text(
        CONFIG_YAML.format(channel_id=CHANNEL, name=NAME, tz="Asia/Colombo", digest="17:30:00", allowlisted="true", sharon=SHARON),
        encoding="utf-8",
    )
    return directory


@pytest.fixture()
def runner():
    path = Path(__file__).parents[2] / "scripts" / "run_scheduler.py"
    spec = importlib.util.spec_from_file_location("run_scheduler_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def only(scheduler, fragment: str):
    """Keep one job in the scheduler, so a test can look at that job alone."""
    for job in scheduler.get_jobs():
        if fragment not in job.id:
            scheduler.remove_job(job.id)
    assert [job.id for job in scheduler.get_jobs()] != [], f"no job matches {fragment!r}"
    return scheduler


def run_one(scheduler, moment) -> str:
    (outcome,) = run_full_cycle(scheduler, moment)
    assert outcome.ok, outcome.line()
    return outcome.detail


def channel_scheduler(db, channels):
    scheduler = build_scheduler([], ScriptedGateway(), db_path=db)
    entries = add_channel_brief_jobs(scheduler, [NAME], db_path=db, config_dir=channels)
    return scheduler, entries


# --- the jobs, one by one ----------------------------------------------------------------------------------------------------------------


def test_the_morning_brief_is_approved_and_posted_through_the_live_publisher(flow, runner, seeded_db_path):
    scheduler = only(build_scheduler([default_project_schedule_config()], runner._gateway("scripted"), db_path=seeded_db_path), "morning_brief")

    detail = run_one(scheduler, datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc))

    assert "auto_sent" in detail
    (brief,) = flow.to(SAMPLE_CHANNEL)
    assert brief.strip()


def test_the_end_of_day_summary_is_approved_and_posted_through_the_live_publisher(flow, runner, seeded_db_path):
    scheduler = only(build_scheduler([default_project_schedule_config()], runner._gateway("scripted"), db_path=seeded_db_path), "end_of_day")

    detail = run_one(scheduler, datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc))

    assert "auto_sent" in detail
    assert len(flow.to(SAMPLE_CHANNEL)) == 1


def test_a_channels_morning_brief_is_built_from_p1s_record_and_posted_to_that_channel(flow, seeded_db_path, channels, outcomes, p1):  # noqa: F811
    outcomes("2026-10-07", blockers=[evidence("m1", "A real blocker.")])
    scheduler, _ = channel_scheduler(seeded_db_path, channels)

    detail = run_one(only(scheduler, "channel_morning"), THURSDAY_MORNING)

    assert "auto_sent" in detail
    assert any("A real blocker." in text for text in flow.to(CHANNEL))


def test_a_channels_evening_summary_is_built_from_todays_record_and_posted_to_that_channel(flow, seeded_db_path, channels, outcomes, p1):  # noqa: F811
    outcomes("2026-10-08", decisions=[evidence("m1", "We agreed to keep the poll at five minutes.")])
    scheduler, _ = channel_scheduler(seeded_db_path, channels)

    detail = run_one(only(scheduler, "channel_evening"), THURSDAY_EVENING)

    assert "auto_sent" in detail
    assert any("keep the poll at five minutes" in text for text in flow.to(CHANNEL))


def test_the_tracker_delta_posts_what_changed_in_the_tracker_to_the_channel(flow, seeded_db_path, channels):
    scheduler, entries = channel_scheduler(seeded_db_path, channels)
    tracker_delta.add_tracker_delta_jobs(scheduler, entries, ScriptedSummaryGateway(), db_path=seeded_db_path)

    detail = run_one(only(scheduler, "tracker_delta"), SEEDED_EVENING)

    assert "summarised" in detail and "auto_sent" in detail
    (post,) = flow.to(CHANNEL)
    assert post.startswith("Tracker changes — 2026-09-16") and "PM-016 moved from in_progress to done" in post


def test_the_tracker_delta_on_a_quiet_day_posts_nothing_and_says_so(flow, seeded_db_path, channels):
    scheduler, entries = channel_scheduler(seeded_db_path, channels)
    tracker_delta.add_tracker_delta_jobs(scheduler, entries, ScriptedSummaryGateway(), db_path=seeded_db_path)

    detail = run_one(only(scheduler, "tracker_delta"), datetime(2026, 9, 22, 12, 30, tzinfo=timezone.utc))

    assert "skipped_quiet" in detail and flow.posts == []


def test_risk_gaps_propose_a_risk_log_entry_for_each_blocker_without_one_and_post_nothing(flow, seeded_db_path, channels):
    scheduler, entries = channel_scheduler(seeded_db_path, channels)
    risk_gaps.add_risk_gap_job(scheduler, entries, db_path=seeded_db_path, gateway_kind="scripted")

    detail = run_one(only(scheduler, risk_gaps.JOB_ID), SEEDED_SPRINT)

    assert detail.startswith("proposed")
    pending = ProposalStore(seeded_db_path).list_by_status(PENDING)
    assert len(pending) == 2  # PM-014 and PM-015: a person decides each, so nothing is posted
    assert flow.posts == []


def test_the_weekly_report_is_drafted_for_a_person_and_never_posted(flow, seeded_db_path):
    scheduler = build_scheduler([], ScriptedGateway(), db_path=seeded_db_path)
    weekly.add_weekly_report_job(scheduler, db_path=seeded_db_path, gateway=ScriptedWeeklyGateway())

    run_one(only(scheduler, weekly.JOB_ID), datetime(2026, 9, 18, 12, 30, tzinfo=timezone.utc))

    drafts = [p for p in ProposalStore(seeded_db_path).list_by_status(PENDING) if p.type == WEEKLY_REPORT_PROPOSAL_TYPE]
    assert len(drafts) == 1
    assert flow.posts == []


# --- the whole script, live ----------------------------------------------------------------------------------------------------------------


def _live_cycle(runner, flow_db, channels, monkeypatch, at: str) -> int:
    monkeypatch.setattr(runner, "add_channel_brief_jobs", partial(add_channel_brief_jobs, config_dir=channels))
    monkeypatch.setenv("PM_AUTO_APPROVE", "1")
    return runner.main([
        "--db", str(flow_db), "--once", "--job", "all", "--at", at, "--gateway", "scripted", "--mode", "live",
        "--channel-briefs", NAME, "--tracker-delta", "--risk-gaps", "--risk-gaps-gateway", "scripted",
        "--weekly-report", "--weekly-gateway", "scripted",
    ])


def _job_lines(out: str) -> list[str]:
    return [line for line in out.splitlines() if line.startswith(("ok ", "FAILED", "waiting"))]


def test_the_script_runs_every_job_once_in_live_mode_when_all_are_due_and_every_post_goes_to_the_stand_in_flow(
    flow, runner, seeded_db_path, channels, outcomes, p1, monkeypatch, capsys  # noqa: F811
):
    outcomes("2026-10-08", blockers=[evidence("m1", "A real blocker.")])
    outcomes("2026-10-09", decisions=[evidence("m2", "We agreed to keep the poll at five minutes.")])

    code = _live_cycle(runner, seeded_db_path, channels, monkeypatch, "2026-10-09T18:30")  # Friday evening: everything is due

    out = capsys.readouterr().out
    assert code == 0, out
    lines = _job_lines(out)
    assert len(lines) == 5 and all(line.startswith("ok ") for line in lines), out  # two channel briefs, tracker delta, risk gaps, weekly report
    assert "Full cycle: 5 ran, 0 not due yet." in out
    assert any("A real blocker." in text for text in flow.to(CHANNEL))
    assert any("keep the poll at five minutes" in text for text in flow.to(CHANNEL))
    assert {post["target"] for post in flow.posts} == {CHANNEL}


def test_a_live_cycle_in_the_morning_posts_the_morning_brief_and_makes_no_half_day_report(
    flow, runner, seeded_db_path, channels, outcomes, p1, monkeypatch, capsys  # noqa: F811
):
    outcomes("2026-10-07", blockers=[evidence("m1", "A real blocker.")])
    outcomes("2026-10-08", decisions=[evidence("m2", "We agreed to keep the poll at five minutes.")])

    code = _live_cycle(runner, seeded_db_path, channels, monkeypatch, "2026-10-08T10:00")  # Thursday morning

    out = capsys.readouterr().out
    assert code == 0, out
    assert [line.split()[0] for line in _job_lines(out)] == ["ok", "waiting", "waiting", "ok", "waiting"]
    assert any("A real blocker." in text for text in flow.to(CHANNEL))
    assert not any("keep the poll at five minutes" in text for text in flow.to(CHANNEL))  # today's record is for the evening
    assert "2 ran, 3 not due yet." in out


def test_a_second_cycle_changes_nothing_because_each_days_report_is_made_once(
    flow, runner, seeded_db_path, channels, outcomes, p1, monkeypatch, capsys  # noqa: F811
):
    outcomes("2026-10-08", blockers=[evidence("m1", "A real blocker.")])
    outcomes("2026-10-09", decisions=[evidence("m2", "We agreed to keep the poll at five minutes.")])
    _live_cycle(runner, seeded_db_path, channels, monkeypatch, "2026-10-09T18:30")
    first = len(flow.posts)
    capsys.readouterr()

    code = _live_cycle(runner, seeded_db_path, channels, monkeypatch, "2026-10-09T18:30")

    assert code == 0 and first > 0
    assert len(flow.posts) == first
