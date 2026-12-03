"""The second P2's settings: only what it needs is copied, what keeps it apart from the first is fixed, and no value is ever printed."""

from __future__ import annotations

import importlib.util
import stat
from datetime import datetime, timezone
from pathlib import Path

import pytest
from dotenv import dotenv_values

from pm.azure_devops_instance import RISK_LOG, SetupRefused, write_instance
from pm.jobs import tracker_delta_job
from pm.reporting.scripted_summary import ScriptedSummaryGateway
from pm.risklog.csv_store import CsvRiskLog
from pm.scheduling.channel_briefs import channel_entries

REPO = Path(__file__).resolve().parents[2]
SECRET = "s3cret-value-with-#-and-'-and-\\-in-it"
SOURCE = {
    "AZURE_DEVOPS_ORG_URL": "https://dev.azure.com/example",
    "AZURE_DEVOPS_PAT": "fake-read-token",
    "AZURE_DEVOPS_PROJECT": "Field Service Portal",
    "AZURE_DEVOPS_LOADER_PAT": "fake-write-token",
    "POWER_AUTOMATE_FLOW_URL": "https://example.invalid/flow?a=1&sig=abc",
    "PM_APPROVER_IDS": "a.person",
    "AWS_SECRET_ACCESS_KEY": "placeholder",
    "TEAMS_PUBLISHER_MODE": "power_automate",
    "TEAMS_PUBLISHER_LOG_PATH": "/the/first/folder/log.jsonl",
    "PM_TRACKER": "jira",
    "PM_SUPABASE_MIRROR": "1",
    "SUPABASE_DB_URL": "postgres://example.invalid/first",
    "JIRA_API_TOKEN": "fake-jira-token",
    "PM_COPILOT_API_KEY": "fake-card-key",
}


def _dotenv_line(name: str, value: str) -> str:
    """One line the way a person would write it, quoted so that every character is kept."""
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")
    return f"{name}='{escaped}'\n"


@pytest.fixture()
def folders(tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    values = {**SOURCE, "AWS_SECRET_ACCESS_KEY": SECRET}
    (first / ".env").write_text("".join(_dotenv_line(name, value) for name, value in values.items()))
    return first / ".env", second


def test_it_reads_azure_devops_alone_and_leaves_what_is_the_firsts_behind(folders):
    source, folder = folders

    write_instance(source, folder)
    made = dotenv_values(folder / ".env")

    assert made["PM_TRACKER"] == "azure_devops" and made["PM_TRACKER_ONLY"] == "1" and made["PM_MESSAGE_LABEL"] == "[Azure DevOps]"
    assert made["PM_SUPABASE_MIRROR"] == "0" and made["PM_RISK_LOG_SYNC"] == "0" and made["PM_RISK_LOG_CSV"] == RISK_LOG
    assert not {"JIRA_API_TOKEN", "SUPABASE_DB_URL", "PM_COPILOT_API_KEY", "AZURE_DEVOPS_LOADER_PAT", "TEAMS_PUBLISHER_LOG_PATH"} & set(made)
    assert made["PM_CHANNEL_BRIEFS"] == "p1-agent-test"


def test_a_value_with_awkward_characters_arrives_unchanged(folders):
    source, folder = folders

    write_instance(source, folder)
    made = dotenv_values(folder / ".env")

    assert made["AWS_SECRET_ACCESS_KEY"] == SECRET and made["POWER_AUTOMATE_FLOW_URL"] == SOURCE["POWER_AUTOMATE_FLOW_URL"]


def test_only_the_owner_can_read_it_and_the_risk_log_starts_empty(folders):
    source, folder = folders

    write_instance(source, folder)

    assert stat.S_IMODE((folder / ".env").stat().st_mode) == 0o600
    assert CsvRiskLog(folder / RISK_LOG).list_risks() == []


def test_the_new_database_is_empty_and_a_tracker_job_can_run_on_it(folders, monkeypatch):
    source, folder = folders
    monkeypatch.setenv("PM_TRACKER", "mock")
    ((config, name),) = channel_entries(["p1-agent-test"])

    write_instance(source, folder)
    moment = datetime(2026, 9, 16, 12, 30, tzinfo=timezone.utc)
    result = tracker_delta_job.run_tracker_delta_job(config, name, ScriptedSummaryGateway(), moment=moment, db_path=folder / "data" / "pm.db")

    assert result.status == tracker_delta_job.SKIPPED_QUIET, result.detail  # nothing in it, and nothing missing from it


def test_it_never_overwrites_a_settings_file(folders):
    source, folder = folders
    (folder / ".env").write_text("KEEP=me\n")

    with pytest.raises(SetupRefused, match="already exists"):
        write_instance(source, folder)

    assert (folder / ".env").read_text() == "KEEP=me\n"


def test_it_will_not_write_over_the_first_p2s_own_settings(folders):
    source, _folder = folders
    before = source.read_text()

    with pytest.raises(SetupRefused, match="already exists"):
        write_instance(source, source.parent)

    assert source.read_text() == before


def test_a_missing_setting_is_named_and_nothing_is_written(folders):
    source, folder = folders
    source.write_text('AZURE_DEVOPS_PAT="fake-read-token"\n')

    with pytest.raises(SetupRefused) as refused:
        write_instance(source, folder)

    assert "POWER_AUTOMATE_FLOW_URL" in str(refused.value) and "fake-read-token" not in str(refused.value)
    assert list(folder.iterdir()) == []  # no settings, no risk log, no database


def test_the_script_prints_names_and_never_a_value(folders, capsys):
    source, folder = folders
    spec = importlib.util.spec_from_file_location("setup_instance_script", REPO / "scripts" / "setup_azure_devops_instance.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    code = script.main(["--from", str(source)], folder=folder)

    out = capsys.readouterr().out
    assert code == 0 and "AZURE_DEVOPS_PAT" in out
    assert not [v for v in (*SOURCE.values(), SECRET) if len(v) > 8 and v in out and v not in ("Field Service Portal",)]
