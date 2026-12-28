"""--tracker-only: a second P2 that reads another tracker posts only what is built from it.

The channels are still named, because they say where the tracker posts go, but no brief is made from their chat (the first P2 already posts those), and each
post says which P2 it came from.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore

from pm.approval.service import ApprovalPolicy
from pm.jobs import tracker_delta_job
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.scheduling.channel_briefs import channel_entries

REPO = Path(__file__).resolve().parents[2]
CHANNEL = "p1-agent-test"
WITH_A_CHANGE = datetime(2026, 9, 16, 11, 30, tzinfo=timezone.utc)  # Wed 17:00 in Colombo: the seed has PM-016 finished that morning


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("TEAMS_PUBLISHER_LOG_PATH", str(tmp_path / "log.jsonl"))
    for name in ("PM_AUTO_APPROVE", "PM_MESSAGE_LABEL", "PM_TRACKER_ONLY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture()
def runner():
    path = REPO / "scripts" / "run_scheduler.py"
    spec = importlib.util.spec_from_file_location("run_scheduler_tracker_only", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def schedule(db: Path, *args, **env) -> tuple[int, str]:
    """`run_scheduler.py --print-schedule` in its own process, so no setting from a .env file reaches it."""
    unset = {name: "" for name in ("PM_TRACKER_DELTA", "PM_TRACKER_ONLY", "PM_CHANNEL_BRIEFS", "PM_WEEKLY_REPORT", "PM_RISK_GAPS", "PM_MESSAGE_LABEL", "PM_MORNING_FROM_TRACKER", "PM_EVENING_FROM_TRACKER")}
    clean = {"PATH": "/usr/bin:/bin", "HOME": str(Path.home()), **unset, **env}
    done = subprocess.run(
        [sys.executable, "scripts/run_scheduler.py", "--print-schedule", "--db", str(db), *args],
        cwd=REPO, env=clean, capture_output=True, text=True, timeout=120, check=False,
    )
    return done.returncode, done.stdout


def test_the_label_is_put_on_each_channels_config_ready_to_stand_before_a_title(monkeypatch):
    monkeypatch.setenv("PM_MESSAGE_LABEL", "  [Azure DevOps]  ")

    ((config, name),) = channel_entries([CHANNEL])

    assert config.message_label == "[Azure DevOps] " and name == CHANNEL


def test_without_a_label_nothing_is_added():
    ((config, _name),) = channel_entries([CHANNEL])

    assert config.message_label == ""


def test_a_tracker_changes_post_says_which_tracker_it_is(monkeypatch, seeded_db_path):
    monkeypatch.setenv("PM_MESSAGE_LABEL", "[Azure DevOps]")
    ((config, name),) = channel_entries([CHANNEL])

    result = tracker_delta_job.run_tracker_delta_job(
        config, name, ScriptedSummaryGateway(), moment=WITH_A_CHANGE, db_path=seeded_db_path, policy=ApprovalPolicy(approver_ids=frozenset({"a.person"}))
    )

    assert result.status == tracker_delta_job.SUMMARISED
    (proposal,) = ProposalStore(seeded_db_path).list_by_status(PENDING)
    assert proposal.payload["content"].startswith("[Azure DevOps] Tracker changes — 2026-09-16")


def test_only_the_tracker_jobs_are_scheduled_for_the_named_channel(tmp_path):
    code, out = schedule(tmp_path / "x.db", "--tracker-only", "--tracker-delta", "--risk-gaps", "--channel-briefs", CHANNEL, PM_MESSAGE_LABEL="[Azure DevOps]")

    assert code == 0
    assert "channel_morning" not in out and "channel_evening" not in out and "morning_brief" not in out
    assert "tracker_delta" in out and "risk_gaps" in out
    assert "nothing is proposed from this channel's chat; posts are labelled [Azure DevOps]" in out


def test_without_the_flag_the_briefs_are_still_scheduled(tmp_path):
    code, out = schedule(tmp_path / "x.db", "--tracker-delta", "--channel-briefs", CHANNEL)

    assert code == 0 and "channel_morning" in out and "channel_evening" in out and "tracker only" not in out


def test_the_flag_can_also_be_set_in_the_environment(tmp_path):
    code, out = schedule(tmp_path / "x.db", "--tracker-delta", "--channel-briefs", CHANNEL, PM_TRACKER_ONLY="1")

    assert code == 0 and "channel_morning" not in out and "tracker only" in out


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        (["--tracker-only", "--print-schedule", "--channel-briefs", ""], "needs --channel-briefs"),
        (["--tracker-only", "--print-schedule", "--channel-briefs", CHANNEL, "--with-sample-project"], "cannot be used together"),
        (["--tracker-only", "--once", "--channel-briefs", CHANNEL], "runs no single morning job"),
        (["--tracker-only", "--once", "--job", "end-of-day", "--channel-briefs", CHANNEL], "runs no single end-of-day job"),
    ],
)
def test_a_request_that_would_schedule_something_else_is_refused(runner, tmp_path, capsys, args, reason):
    db = tmp_path / "x.db"

    code = runner.main(["--db", str(db), "--gateway", "scripted", *args])

    assert code == 2 and reason in capsys.readouterr().out and not db.exists()


def test_a_full_cycle_runs_only_the_tracker_jobs(runner, seeded_db_path, capsys):
    code = runner.main([
        "--db", str(seeded_db_path), "--gateway", "scripted", "--tracker-only", "--tracker-delta", "--channel-briefs", CHANNEL,
        "--once", "--job", "all", "--at", "2026-09-16T18:00", "--no-catch-up",
    ])

    out = capsys.readouterr().out
    assert code == 0, out
    assert "pm:tracker_delta:" in out and "pm:channel_" not in out


def test_the_weekly_draft_is_a_tracker_job_and_can_be_made_on_its_own(runner, seeded_db_path, capsys):
    code = runner.main([
        "--db", str(seeded_db_path), "--tracker-only", "--channel-briefs", CHANNEL, "--once", "--job", "weekly", "--weekly-gateway", "none",
        "--at", "2026-09-18T18:00",
    ])

    out = capsys.readouterr().out
    assert code == 0 and "weekly report: proposed" in out, out


@pytest.mark.parametrize(
    ("flags", "watched"),
    [
        (["--tracker-evening"], {"tracker": True}),
        ([], {}),
        (["--tracker-only", "--tracker-evening"], {"tracker": True, "batches": False}),
        (["--tracker-only", "--tracker-morning"], None),  # no evening brief of its own, so nothing to send early
    ],
)
def test_a_running_scheduler_watches_for_the_summary_with_the_evening_briefs_own_options(
    runner, monkeypatch, tmp_path, seeded_db_path, flags, watched,
):
    monkeypatch.setenv("PM_HEARTBEAT_PATH", str(tmp_path / "beat"))
    for name in ("PM_EVENING_FROM_TRACKER", "PM_MORNING_FROM_TRACKER", "PM_TRACKER_DELTA", "PM_RISK_GAPS", "PM_WEEKLY_REPORT", "PM_RISK_AGENT"):
        monkeypatch.delenv(name, raising=False)
    calls = []
    monkeypatch.setattr(runner, "watch_for_summaries", lambda entries, **options: calls.append(([n for _, n in entries], options)))

    def stop(_seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(runner._time, "sleep", stop)
    monkeypatch.setattr(runner, "stop_waiting", lambda: None)

    code = runner.main(["--channel-briefs", CHANNEL, "--db", str(seeded_db_path), "--gateway", "scripted", "--no-catch-up", *flags])

    assert code == 0
    assert calls == ([] if watched is None else [([CHANNEL], {"db_path": str(seeded_db_path), **watched})])


@pytest.mark.parametrize(("setting", "scheduled"), [("1", True), ("", False)])
def test_the_batches_job_is_scheduled_only_where_the_operator_asked_for_it(seeded_db_path, setting, scheduled):
    code, out = schedule(seeded_db_path, "--tracker-only", "--channel-briefs", CHANNEL, PM_TRACKER_ONLY_BATCHES=setting)

    assert code == 0
    assert ("batches are proposed from this channel's chat once a day" in out) is scheduled
