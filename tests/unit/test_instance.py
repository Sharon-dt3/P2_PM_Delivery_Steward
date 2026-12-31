"""One project's own P2 (pm.instance): its own settings and data, the sign-ins from the main file, and a channel of its own choosing."""

from __future__ import annotations

import json
import os
from datetime import datetime, time, timezone

import pytest

from pm import channel_check
from pm.channelbrief.identity import identify
from pm.channelbrief.tracker_section import NoTrackerBrief, in_hand
from pm.instance import InstanceRefused, enter, entered
from pm.jobs.channel_brief_job import run_channel_brief_job
from pm.scheduling import risk_gaps
from pm.scheduling.channel_briefs import (
    UnknownChannel,
    channel_entries,
    resolve_channel,
)
from pm.scheduling.config import default_project_schedule_config
from pm.state.snapshot import ChannelSnapshot, NormalizedItem, ProjectSnapshot

CHANNEL = "19:abc123@thread.tacv2"


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    """A main settings file and an instance folder beside it, with the environment and working folder put back afterwards."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(os, "environ", dict(os.environ))
    (tmp_path / "main.env").write_text("PM_APPROVER_IDS=lead\nJIRA_API_TOKEN=shared\nPM_CHANNEL_BRIEFS=main-channel\nPM_JIRA_PROJECTS=*\n")
    home = tmp_path / "instances" / "pm-jira-abc"
    home.mkdir(parents=True)
    (home / ".env").write_text(
        "BASE_SETTINGS=../../main.env\nPM_TRACKER=jira\nPM_JIRA_PROJECTS=ABC\nPM_CHANNEL_BRIEFS=team-abc\n"
        f"PM_TEAMS_CHANNEL_IDS=team-abc={CHANNEL}\nPM_AGENT_NAME=pm-jira-abc\nPM_PROJECT_NAME=Abc\n"
    )
    return home


def test_an_instance_takes_the_sign_ins_from_the_main_file_and_everything_else_from_its_own(folder):
    environ: dict[str, str] = {}

    enter(folder, environ)

    assert (environ["JIRA_API_TOKEN"], environ["PM_APPROVER_IDS"]) == ("shared", "lead")
    assert (environ["PM_JIRA_PROJECTS"], environ["PM_CHANNEL_BRIEFS"]) == ("ABC", "team-abc")
    assert environ["PM_DB_PATH"] == "data/pm.db" and environ["PM_FOLLOW_SUMMARIZER"] == "1"
    assert environ["PM_AUTO_SAVE_REPORTS_FOR"] == CHANNEL
    assert os.getcwd() == str(folder.resolve())
    assert (folder / "data" / "pm.db").is_file() and (folder / "data" / "risk_log.csv").read_text().startswith("id,title")


def test_the_sign_ins_are_those_of_the_file_it_names_even_when_the_main_settings_were_loaded_first(folder):
    """An instance for Azure DevOps names another agent's settings; the script has loaded the main ones before it knows it is an instance."""
    main = folder.parents[1] / "main.env"
    (folder.parents[1] / "other.env").write_text("JIRA_API_TOKEN=theirs\n")
    (folder / ".env").write_text("BASE_SETTINGS=../../other.env\n")
    environ = {"JIRA_API_TOKEN": "shared", "PM_APPROVER_IDS": "lead", "DEB_KILL_SWITCH_FILE": "/held"}

    enter(folder, environ, main_settings=main)

    assert environ["JIRA_API_TOKEN"] == "theirs"
    assert "PM_APPROVER_IDS" not in environ  # the file it names has none, and the main one is not its own
    assert environ["DEB_KILL_SWITCH_FILE"] == "/held"  # set from outside, so left as it is


def test_an_instance_with_no_channel_never_takes_the_main_one(folder):
    (folder / ".env").write_text("BASE_SETTINGS=../../main.env\n")
    environ = {"PM_CHANNEL_BRIEFS": "main-channel", "PM_JIRA_PROJECTS": "*"}

    enter(folder, environ)

    assert (environ["PM_CHANNEL_BRIEFS"], environ["PM_JIRA_PROJECTS"]) == ("", "")


def test_entering_again_keeps_what_the_instance_holds(folder):
    enter(folder, {})
    (folder / "data" / "risk_log.csv").write_text("id,title,description,severity,status,related_item_id,opened_at\nRISK-001,a,b,low,open,,2026-01-01\n")

    enter(folder, {})

    assert "RISK-001" in (folder / "data" / "risk_log.csv").read_text()


@pytest.mark.parametrize("settings", [None, "PM_TRACKER=jira\n", "BASE_SETTINGS=../../gone.env\n"])
def test_a_folder_without_its_settings_is_refused(folder, settings):
    (folder / ".env").unlink() if settings is None else (folder / ".env").write_text(settings)

    with pytest.raises(InstanceRefused):
        enter(folder, {})


def test_no_instance_option_changes_nothing(folder):
    before = os.getcwd()

    entered(["--print-schedule"])

    assert os.getcwd() == before


def test_an_instance_posts_to_the_channel_it_names_on_its_own_calendar(folder, tmp_path):
    enter(folder)

    [(config, name)] = channel_entries(["team-abc"], config_dir=tmp_path / "no_p1_channels")

    assert (name, config.channel_id, config.timezone) == ("team-abc", CHANNEL, "Asia/Colombo")
    assert config.working_days == ["Mon", "Tue", "Wed", "Thu", "Fri"]
    assert (config.morning_brief_time, config.end_of_day_time) == (time(8, 0), time(17, 45))
    with pytest.raises(UnknownChannel):
        resolve_channel("another", config_dir=tmp_path / "no_p1_channels")


def test_an_instance_runs_at_the_times_its_settings_name(folder, tmp_path):
    with (folder / ".env").open("a", encoding="utf-8") as settings:
        settings.write("PM_CHANNEL_MORNING_AT=09:30\nPM_CHANNEL_EVENING_AT=16:00\nPM_CHANNEL_WORKING_DAYS=Mon,Wed\n")
    enter(folder)

    [(config, _name)] = channel_entries(["team-abc"], config_dir=tmp_path / "no_p1_channels")

    assert (config.morning_brief_time, config.end_of_day_time) == (time(9, 30), time(16, 0))
    assert config.working_days == ["Mon", "Wed"]
    assert risk_gaps.run_time(config) == time(9, 40)  # the gap check follows the morning brief


def test_the_main_agent_names_no_channel_and_labels_nothing(monkeypatch):
    for name in ("PM_TEAMS_CHANNEL_IDS", "PM_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)

    assert identify("the brief", CHANNEL) == "the brief"


def test_an_instance_says_who_made_the_message_above_and_below_it(folder):
    enter(folder)

    said = identify("the brief\n", CHANNEL)

    assert said == (
        "*Agent: pm-jira-abc · Project: Abc · Channel: team-abc*\n\nthe brief\n\n*Made by pm-jira-abc for Abc, posted to team-abc.*\n"
    )


def test_an_instance_writes_to_its_own_database_and_not_the_main_one(folder):
    enter(folder)

    from pm.approval.proposals import propose_weekly_report

    propose_weekly_report(text="t", figures=[], snapshots={"end": "2026-12-25"}, week_ending="2026-12-25")

    assert (folder / "data" / "pm.db").stat().st_size > 0


def _snapshot(*items: NormalizedItem, sprints=()) -> ProjectSnapshot:
    return ProjectSnapshot(
        taken_at="2026-12-25T02:30:00+00:00", timezone="Asia/Colombo", items=list(items), sprints=list(sprints), commits=[],
        channel=ChannelSnapshot(channel_id=CHANNEL, messages=[]),
    )


def test_one_project_with_no_sprint_reports_its_work_in_hand_only_when_told_to(monkeypatch):
    blocked = NormalizedItem(id="ABC-1", title="a", status="blocked", raw_status="Blocked", created_at="2026-12-01", sprint_id="", assignee_id=None)
    waiting = blocked.model_copy(update={"id": "ABC-2", "status": "backlog", "raw_status": "To Do"})

    monkeypatch.delenv("PM_BRIEF_WITHOUT_SPRINT", raising=False)
    with pytest.raises(NoTrackerBrief):
        in_hand(_snapshot(blocked, waiting), frozenset())
    monkeypatch.setenv("PM_BRIEF_WITHOUT_SPRINT", "1")

    assert [item.id for item in in_hand(_snapshot(blocked, waiting), frozenset()).items] == ["ABC-1"]


class _Publisher:
    def __init__(self, fails: bool = False) -> None:
        self.sent: list[tuple[str, str]] = []
        self.fails = fails

    def post_channel_message(self, channel_id: str, content: str) -> dict:
        if self.fails:
            raise RuntimeError("the kill switch is pressed")
        self.sent.append((channel_id, content))
        return {"ok": True}


@pytest.mark.parametrize("fails", [False, True])
def test_the_test_message_says_whether_the_channel_took_it(folder, capsys, fails):
    publisher = _Publisher(fails)
    now = datetime(2026, 12, 25, 5, 0, tzinfo=timezone.utc)

    code = channel_check.main(["--instance", str(folder), f"--channel={CHANNEL}"], publisher_factory=lambda: publisher, now_fn=lambda: now)

    said = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert (code, said["ok"]) == ((1, False) if fails else (0, True))
    assert [channel for channel, _ in publisher.sent] == ([] if fails else [CHANNEL])


@pytest.mark.parametrize(("setting", "has_chat"), [("0", False), ("1", True)])
def test_a_brief_leaves_the_chat_out_when_told_to(seeded_db_path, monkeypatch, setting, has_chat):
    monkeypatch.setenv("PM_BRIEF_CHAT", setting)

    result = run_channel_brief_job(
        default_project_schedule_config(), "team", "morning", moment=datetime(2026, 9, 16, 2, 30, tzinfo=timezone.utc),
        db_path=seeded_db_path, tracker=True, dry_run=True,
    )

    assert ("From the team chat" in result.message) is has_chat
    assert "From the sample tracker" in result.message


def test_an_instance_reads_its_chat_and_records_risks_itself_even_when_the_main_settings_say_neither(folder):
    main = folder.parents[1] / "main.env"
    main.write_text(main.read_text() + "PM_AUTO_RECORD_RISKS=0\n")
    environ = {"PM_AUTO_RECORD_RISKS": "0"}

    enter(folder, environ, main_settings=main)

    assert environ["PM_TRACKER_ONLY"] == "1" and environ["PM_TRACKER_ONLY_BATCHES"] == "1"  # the second is what reads the chat under the first
    assert environ["PM_AUTO_RECORD_RISKS"] == "1"


def test_a_project_can_still_be_set_to_ask_before_recording_a_risk(folder):
    settings = folder / ".env"
    settings.write_text(settings.read_text() + "PM_AUTO_RECORD_RISKS=0\n")
    environ: dict[str, str] = {}

    enter(folder, environ, main_settings=folder.parents[1] / "main.env")

    assert environ["PM_AUTO_RECORD_RISKS"] == "0"


@pytest.mark.parametrize(("own", "allowed"), [
    ({"PM_JIRA_PROJECTS": "BA"}, "BA"),
    ({"PM_JIRA_PROJECTS": " BA, BCM "}, "BA,BCM"),
    ({"PM_JIRA_PROJECTS": "*"}, ""),
    ({}, ""),
    ({"PM_JIRA_PROJECTS": "BA", "PM_JIRA_COMMENT_PROJECTS": ""}, ""),
    ({"PM_JIRA_PROJECTS": "BA", "PM_JIRA_COMMENT_PROJECTS": "RD"}, "RD"),
])
def test_an_instance_may_comment_on_its_own_project_and_not_on_the_main_agents(tmp_path, monkeypatch, own, allowed):
    main = tmp_path / "main.env"
    main.write_text("PM_JIRA_COMMENT_PROJECTS=DEB\n", encoding="utf-8")
    folder = tmp_path / "instance"
    folder.mkdir()
    (folder / ".env").write_text("".join(f"{k}={v}\n" for k, v in {"BASE_SETTINGS": "../main.env", **own}.items()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    environ: dict[str, str] = {}

    enter(folder, environ, main_settings=main)

    assert environ["PM_JIRA_COMMENT_PROJECTS"] == allowed


@pytest.mark.parametrize(("own", "allowed"), [
    ({"AZURE_DEVOPS_PROJECT": "Field Service Portal"}, "Field Service Portal"),
    ({}, ""),  # never the main agent's
    ({"AZURE_DEVOPS_PROJECT": "Field Service Portal", "PM_AZURE_DEVOPS_COMMENT_PROJECTS": ""}, ""),
])
def test_an_instance_may_comment_on_its_own_azure_devops_project_only(tmp_path, monkeypatch, own, allowed):
    main = tmp_path / "main.env"
    main.write_text("AZURE_DEVOPS_PROJECT=Main Project\nPM_AZURE_DEVOPS_COMMENT_PROJECTS=Main Project\n", encoding="utf-8")
    folder = tmp_path / "instance"
    folder.mkdir()
    (folder / ".env").write_text("".join(f"{k}='{v}'\n" for k, v in {"BASE_SETTINGS": "../main.env", **own}.items()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    environ: dict[str, str] = {}

    enter(folder, environ, main_settings=main)

    assert environ["PM_AZURE_DEVOPS_COMMENT_PROJECTS"] == allowed
