"""The standard interface DEB expects of every agent (DEB's EN-01): a `--mode` flag and a heartbeat.

`--mode log-only` or `--mode live` is the one switch DEB uses to start P2 safely. It maps onto the
setting P2 already has, TEAMS_PUBLISHER_MODE. The heartbeat is a file P2 touches while the scheduler
runs, so DEB can tell a running agent from a stopped one.
"""

from __future__ import annotations

import importlib.util
import os
from datetime import datetime
from pathlib import Path

import pytest

from pm import standard_interface as interface


@pytest.fixture()
def runner():
    path = Path(__file__).parents[2] / "scripts" / "run_scheduler.py"
    spec = importlib.util.spec_from_file_location("run_scheduler_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("TEAMS_PUBLISHER_LOG_PATH", str(tmp_path / "log.jsonl"))
    monkeypatch.setenv(interface.HEARTBEAT_VARIABLE, str(tmp_path / "beat" / "scheduler.beat"))
    monkeypatch.delenv("PM_AUTO_APPROVE", raising=False)


def _start(runner, db_path, *extra):
    return runner.main(["--db", str(db_path), "--gateway", "scripted", *extra], block=False)


def test_log_only_wins_over_a_live_setting_in_the_environment(runner, seeded_db_path, monkeypatch):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "power_automate")

    _start(runner, seeded_db_path, "--mode", "log-only")

    assert os.environ["TEAMS_PUBLISHER_MODE"] == "mock"


def test_live_selects_power_automate(runner, seeded_db_path, monkeypatch):
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", "http://127.0.0.1:9/nothing")

    _start(runner, seeded_db_path, "--mode", "live")

    assert os.environ["TEAMS_PUBLISHER_MODE"] == "power_automate"


def test_without_mode_the_environment_is_left_alone(runner, seeded_db_path, monkeypatch):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "power_automate")
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", "http://127.0.0.1:9/nothing")

    _start(runner, seeded_db_path)

    assert os.environ["TEAMS_PUBLISHER_MODE"] == "power_automate"


def test_an_unknown_mode_is_refused(runner, seeded_db_path):
    with pytest.raises(SystemExit) as stopped:
        _start(runner, seeded_db_path, "--mode", "half-live")

    assert stopped.value.code == 2


def test_the_mode_applies_to_a_single_run_as_well(runner, seeded_db_path, monkeypatch):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "power_automate")
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", "http://127.0.0.1:9/nothing")

    runner.main(["--db", str(seeded_db_path), "--once", "--at", "2026-09-19T08:00",
                 "--gateway", "scripted", "--mode", "log-only"])

    assert os.environ["TEAMS_PUBLISHER_MODE"] == "mock"


def test_the_heartbeat_is_kept_while_the_scheduler_runs_and_removed_when_it_stops(
    runner, seeded_db_path, monkeypatch, tmp_path
):
    beat = tmp_path / "beat" / "scheduler.beat"
    seen: list[bool] = []

    def pause(_seconds: float) -> None:
        seen.append(beat.exists())
        raise KeyboardInterrupt

    monkeypatch.setattr(runner._time, "sleep", pause)

    assert runner.main(["--db", str(seeded_db_path), "--gateway", "scripted"]) == 0

    assert seen == [True]
    assert not beat.exists()


def test_the_running_scheduler_keeps_beating_not_just_once(runner, seeded_db_path, monkeypatch, tmp_path):
    beat = tmp_path / "beat" / "scheduler.beat"
    sleeps: list[int] = []
    after_second_wait: list[bool] = []

    def pause(_seconds: float) -> None:
        sleeps.append(1)
        if len(sleeps) == 1:
            beat.unlink()  # whatever the first beat left is gone, so only a new beat can bring it back
            return
        after_second_wait.append(beat.exists())
        raise KeyboardInterrupt

    monkeypatch.setattr(runner._time, "sleep", pause)

    runner.main(["--db", str(seeded_db_path), "--gateway", "scripted"])

    assert after_second_wait == [True]


def test_a_single_run_leaves_no_heartbeat(runner, seeded_db_path, tmp_path):
    runner.main(["--db", str(seeded_db_path), "--once", "--at", "2026-09-19T08:00", "--gateway", "scripted"])

    assert not (tmp_path / "beat" / "scheduler.beat").exists()


def test_a_beat_records_the_time_and_replaces_the_last_one(tmp_path):
    heartbeat = interface.Heartbeat(tmp_path / "deep" / "x.beat")

    heartbeat.beat()
    first = heartbeat.path.read_text(encoding="utf-8")
    heartbeat.beat()

    assert datetime.fromisoformat(first.strip()).tzinfo is not None
    assert list(heartbeat.path.parent.iterdir()) == [heartbeat.path]


def test_removing_a_heartbeat_that_is_not_there_is_fine(tmp_path):
    interface.Heartbeat(tmp_path / "never.beat").remove()


def test_the_default_heartbeat_sits_in_the_repository_data_folder(monkeypatch):
    monkeypatch.delenv(interface.HEARTBEAT_VARIABLE, raising=False)

    path = interface.Heartbeat.default().path

    assert path.parts[-3:] == ("data", "heartbeat", "scheduler.beat")


def test_a_beat_that_cannot_be_written_does_not_stop_the_scheduler(tmp_path, caplog):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where the heartbeat's folder should be", encoding="utf-8")
    heartbeat = interface.Heartbeat(blocker / "scheduler.beat")

    heartbeat.beat()
    heartbeat.remove()

    assert "heartbeat_not_written" in caplog.text
    assert blocker.read_text(encoding="utf-8").startswith("a file")
