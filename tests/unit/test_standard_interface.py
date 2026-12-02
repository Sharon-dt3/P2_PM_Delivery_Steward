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


# ---- live mode needs somewhere to post to


def _live(runner, db_path, *extra):
    return runner.main(["--db", str(db_path), "--gateway", "scripted", "--mode", "live", *extra], block=False)


@pytest.mark.parametrize("address", [None, "", "   "])
def test_live_mode_without_a_flow_address_refuses_to_start_and_says_why(runner, seeded_db_path, monkeypatch, capsys, tmp_path, address):
    if address is None:
        monkeypatch.delenv("POWER_AUTOMATE_FLOW_URL", raising=False)
    else:
        monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", address)

    code = _live(runner, seeded_db_path)

    out = capsys.readouterr().out
    assert code == 2
    assert "POWER_AUTOMATE_FLOW_URL" in out and "nothing was started" in out
    assert os.environ["TEAMS_PUBLISHER_MODE"] == "mock"  # the refusal came before the mode was applied
    assert not (tmp_path / "beat" / "scheduler.beat").exists()


def test_live_mode_without_a_flow_address_also_refuses_a_single_run(runner, seeded_db_path, monkeypatch, capsys):
    monkeypatch.delenv("POWER_AUTOMATE_FLOW_URL", raising=False)

    code = _live(runner, seeded_db_path, "--once", "--at", "2026-09-16T08:00")

    assert code == 2 and "POWER_AUTOMATE_FLOW_URL" in capsys.readouterr().out


def test_looking_at_the_schedule_in_live_mode_needs_no_flow_address(runner, seeded_db_path, monkeypatch, capsys):
    monkeypatch.delenv("POWER_AUTOMATE_FLOW_URL", raising=False)

    code = _live(runner, seeded_db_path, "--print-schedule")

    assert code == 0 and "morning_brief" in capsys.readouterr().out


def test_log_only_mode_needs_no_flow_address(runner, seeded_db_path, monkeypatch):
    monkeypatch.delenv("POWER_AUTOMATE_FLOW_URL", raising=False)

    assert runner.main(["--db", str(seeded_db_path), "--gateway", "scripted", "--mode", "log-only"], block=False) == 0


# ---- the heartbeat means the scheduler is working, not only that the program is running


class _Thread:
    def __init__(self, alive: bool) -> None:
        self._alive = alive

    def is_alive(self) -> bool:
        return self._alive


class _Scheduler:
    def __init__(self, running: bool, thread=None) -> None:
        self.running = running
        if thread is not None:
            self._thread = thread


def test_a_scheduler_is_working_only_while_it_is_running_with_a_live_thread():
    assert interface.scheduler_is_working(_Scheduler(True, _Thread(True)))
    assert not interface.scheduler_is_working(_Scheduler(False, _Thread(True)))
    assert not interface.scheduler_is_working(_Scheduler(True, _Thread(False)))


def test_a_scheduler_without_a_thread_to_look_at_counts_as_working_while_it_runs():
    assert interface.scheduler_is_working(_Scheduler(True))
    assert not interface.scheduler_is_working(_Scheduler(False))


def test_a_real_scheduler_is_working_after_start_and_not_after_shutdown():
    from apscheduler.schedulers.background import BackgroundScheduler

    scheduler = BackgroundScheduler()
    assert not interface.scheduler_is_working(scheduler)
    scheduler.start()
    try:
        assert interface.scheduler_is_working(scheduler)
    finally:
        scheduler.shutdown(wait=True)
    assert not interface.scheduler_is_working(scheduler)


def test_the_heartbeat_stops_when_the_scheduler_stops_working(runner, seeded_db_path, monkeypatch, tmp_path):
    beat = tmp_path / "beat" / "scheduler.beat"
    state = {"sleeps": 0, "working": True}
    after_stopping: list[bool] = []

    def pause(_seconds: float) -> None:
        state["sleeps"] += 1
        if state["sleeps"] == 1:
            beat.unlink()
            state["working"] = False  # the scheduler has died inside a program that is still alive
            return
        after_stopping.append(beat.exists())
        raise KeyboardInterrupt

    monkeypatch.setattr(runner._time, "sleep", pause)
    monkeypatch.setattr(runner, "scheduler_is_working", lambda _scheduler: state["working"])

    runner.main(["--db", str(seeded_db_path), "--gateway", "scripted"])

    assert after_stopping == [False]
