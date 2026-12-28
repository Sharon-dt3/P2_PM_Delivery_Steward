"""A project's own agent reads its channel's messages only where a work summariser keeps them (pm.channel.summarizer). Temporary folders only."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest
from spine.approval.proposals import PENDING, ProposalStore

from pm.channel import summarizer
from pm.channel.record import record_file
from pm.channel.summarizer import (
    ENV_INSTANCE_FOLDER,
    Summarizer,
    find_summarizer,
    follows,
    shared_with_another_project,
)
from pm.instance import prepare_data
from pm.jobs.channel_brief_job import run_channel_brief_job
from pm.scheduling.config import default_project_schedule_config

CHANNEL = "19:abc123@thread.tacv2"


def channel_file(folder: Path, channel_id: str, name: str = "channel.yaml") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text(f'channel_id: "{channel_id}"\nallowlisted: true\n')


def test_an_added_channels_summarizer_is_found_by_the_channels_id(tmp_path):
    assert find_summarizer(CHANNEL, tmp_path) is None
    added = tmp_path / "instances" / "channel-claims"
    channel_file(added / "channels", CHANNEL)
    channel_file(tmp_path / "instances" / "channel-other" / "channels", "19:other@thread.tacv2")

    assert find_summarizer(CHANNEL, tmp_path) == Summarizer(added / "outcomes", added / "p1.db")  # found with no restart


def test_one_of_the_first_channels_is_read_where_its_summarizer_writes(tmp_path):
    channel_file(tmp_path / "config" / "channels", CHANNEL, "p1-agent-test.yaml")
    (tmp_path / "config" / "channels" / "broken.yaml").write_text("channel_id: [")

    assert find_summarizer(CHANNEL, tmp_path) == Summarizer(tmp_path / "outcomes", tmp_path / "data" / "p1_live.db")
    assert find_summarizer("19:nobody@thread.tacv2", tmp_path) is None


def test_a_channel_is_shared_only_when_another_project_posts_to_it(tmp_path):
    for name, pairs in (("pm-jira-abc", f"claims={CHANNEL}"), ("pm-jira-xyz", "other=19:other@thread.tacv2")):
        (tmp_path / name).mkdir()
        (tmp_path / name / ".env").write_text(f"PM_TEAMS_CHANNEL_IDS={pairs}\n")
    env = {ENV_INSTANCE_FOLDER: str(tmp_path / "pm-jira-abc")}

    assert not shared_with_another_project(CHANNEL, env)

    (tmp_path / "pm-jira-xyz" / ".env").write_text(f"PM_TEAMS_CHANNEL_IDS=claims={CHANNEL}\n")
    assert shared_with_another_project(CHANNEL, env)
    assert not shared_with_another_project(CHANNEL, {})  # the main agent is not a project's own


def test_only_an_instance_follows_a_summarizer():
    assert follows({"PM_FOLLOW_SUMMARIZER": "1"}) and not follows({}) and not follows({"PM_FOLLOW_SUMMARIZER": "0"})


@pytest.mark.parametrize("summarised", [False, True])
def test_a_brief_reads_the_chat_and_proposes_from_it_only_where_a_summarizer_keeps_it(seeded_db_path, tmp_path, monkeypatch, summarised):
    config = default_project_schedule_config()
    p1 = tmp_path / "p1"
    if summarised:
        added = p1 / "instances" / "channel-gamma"
        channel_file(added / "channels", config.channel_id)
        record = record_file(added / "outcomes", config.channel_id, "2026-09-16")
        record.parent.mkdir(parents=True)
        record.write_text(json.dumps({
            "schema_version": "1.0", "channel_id": config.channel_id, "channel_display_name": "Gamma", "date": "2026-09-16", "allowlisted": True,
            "roster": ["wei.chen"], "generated_at": "2026-09-16T11:30:00+00:00", "updates": [], "decisions": [], "questions": [], "participation": [],
            "blockers": [{"message_id": "m4", "text": "PM-014 is still blocked on the staging migration.", "quote": None}],
        }))
    monkeypatch.setattr(summarizer, "P1_REPO_ROOT", p1)
    for name, value in {"PM_FOLLOW_SUMMARIZER": "1", "PM_BRIEF_CHAT": "1", "PM_CHANNEL_BATCHES": "1", "PM_AUTO_APPROVE": "0",
                        "PM_AUTO_RECORD_RISKS": "0", "PM_RISK_LOG_CSV": str(tmp_path / "risks.csv")}.items():
        monkeypatch.setenv(name, value)
    prepare_data(tmp_path / "empty", str(tmp_path / "risks.csv"))

    result = run_channel_brief_job(
        config, "gamma", "evening", moment=datetime(2026, 9, 16, 12, 30, tzinfo=timezone.utc), db_path=seeded_db_path, tracker=True,
    )

    waiting = {p.type for p in ProposalStore(seeded_db_path).list_by_status(PENDING)}
    assert ("From the team chat" in (result.message or "")) is summarised
    assert ("channel_risk_entries" in waiting) is summarised, result.batches


def test_a_projects_own_commits_are_listed_even_with_no_summarizer(seeded_db_path, tmp_path, monkeypatch):
    repo = tmp_path / "claims-api"
    repo.mkdir()

    def git(*args: str, **env: str) -> None:
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env={**os.environ, **env})

    git("init", "-q")
    stamp = "2026-09-16T10:00:00+05:30"
    git("-c", "user.name=Ann", "-c", "user.email=ann@example.test", "commit", "--allow-empty", "-qm", "Add the claim check",
        GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    monkeypatch.setattr(summarizer, "P1_REPO_ROOT", tmp_path / "p1")
    for name, value in {"PM_FOLLOW_SUMMARIZER": "1", "PM_PROJECT_REPOS": str(repo), "PM_COMMIT_AUTHORS": "", "PM_CHANNEL_REPOS": "",
                        "PM_RISK_LOG_CSV": str(tmp_path / "risks.csv")}.items():
        monkeypatch.setenv(name, value)
    prepare_data(tmp_path / "empty", str(tmp_path / "risks.csv"))

    result = run_channel_brief_job(
        default_project_schedule_config(), "claims", "evening", moment=datetime(2026, 9, 16, 12, 30, tzinfo=timezone.utc),
        db_path=seeded_db_path, tracker=True, dry_run=True,
    )

    assert "## Commits on 2026-09-16" in result.message and "Add the claim check" in result.message
    assert "From the team chat" not in result.message
