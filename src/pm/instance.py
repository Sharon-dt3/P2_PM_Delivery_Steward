"""One project's own P2, made and run by DEB (an instance).

An instance is this code started with `--instance <folder>`. The folder holds the instance's settings (`.env`) and its data, and the program works from
that folder, so its database, risk log, reports, logs and model cache are its own and never the main agent's. Its settings hold only what differs from
the main ones: `BASE_SETTINGS` names that file (relative to the folder), for the sign-ins. Every name the instance sets wins, an empty one too. What is
not set by the instance but must not be shared with the main agent (channels, projects, what is scheduled) is set here, never taken from the main file.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import MutableMapping
from pathlib import Path

from dotenv import dotenv_values

from pm.adapters.azure_devops_mapping import AzureDevOpsError
from pm.azure_devops_discovery import ensure_mapping
from pm.channel.summarizer import ENV_INSTANCE_FOLDER
from pm.risklog.csv_store import COLUMNS
from pm.scheduling.own_channels import own_channels
from pm.storage.db import DEFAULT_DB_PATH, init_db

BASE = "BASE_SETTINGS"
_REPO_ROOT = Path(__file__).resolve().parents[2]
# The main agent's settings file, which the scripts load before they know they are an instance.
_MAIN_SETTINGS = _REPO_ROOT / ".env"
RISK_LOG = "data/risk_log.csv"

# Where an instance keeps what it writes, relative to its own folder, and what it must never take from the main settings.
_ITS_OWN = {
    "PM_DB_PATH": str(DEFAULT_DB_PATH),
    "PM_RISK_LOG_CSV": RISK_LOG,
    "PM_RISK_LOG_BASELINE": "data/risk_log_baseline.json",
    "PM_HEARTBEAT_PATH": "data/heartbeat/scheduler.beat",
    "PM_REPORTS_DIR": "data/reports",
    "TEAMS_PUBLISHER_LOG_PATH": "data/outbound_log.jsonl",
    "SPINE_PROMPTS_DIR": str(_REPO_ROOT / "prompts"),
    "SUPABASE_DB_URL": "",
    "PM_SUPABASE_MIRROR": "0",
    "PM_RISK_LOG_SYNC": "0",
    "PM_PEER_CARD_SERVICES": "",
    "PM_CHANNEL_BRIEFS": "",
    "PM_TEAMS_CHANNEL_IDS": "",
    "PM_JIRA_PROJECTS": "",
    "PM_MESSAGE_LABEL": "",
    "PM_CHANNEL_BRIEF_LABEL": "",
}
# What an instance does: the reports for its one project, from the tracker and from the channel it is given.
_WHAT_IT_DOES = {
    "PM_TRACKER_ONLY": "1",
    "PM_MORNING_FROM_TRACKER": "1",
    "PM_EVENING_FROM_TRACKER": "1",
    "PM_BRIEF_WITHOUT_SPRINT": "1",
    "PM_MORNING_BRIEF_PROJECTS": "",
    "PM_WEEKLY_REPORT": "1",
    "PM_RISK_GAPS": "1",
    # What was said in its channel, where a work summarizer keeps a record of it (pm.channel.summarizer): in the briefs, and as proposals.
    "PM_FOLLOW_SUMMARIZER": "1",
    "PM_BRIEF_CHAT": "1",
    "PM_CHANNEL_BATCHES": "1",
    "PM_PROPOSE_TRACKER_WHEN_READ_ONLY": "0",  # no card for a change to a tracker that is only read: approving one could only fail
    "PM_CHANNEL_REPOS": "",
    "PM_TEAMS_TEAM_ID": "",  # the team of its channel, when that is not the posting flow's own
    "PM_PROJECT_REPOS": "",  # named for the project when its channel is chosen; every author's commits, since its people are not the main agent's
    "PM_COMMIT_AUTHORS": "",
    "PM_COMMITMENT_FOLLOWUP": "0",
    "PM_RISK_AGENT": "",
    "PM_TRACKER_DELTA": "",
    "PM_TRACKER_ONLY_BATCHES": "1",  # with PM_TRACKER_ONLY nothing else proposes from the chat: without this its risks and ticket changes are never read
    "PM_AUTO_RECORD_RISKS": "1",  # a new risk-log entry is recorded without asking, as the main agents do; ticket changes still wait for a card
}


class InstanceRefused(Exception):
    """The folder cannot be run as an instance, with the reason in words (never a setting's value)."""


def prepare_data(folder: Path, risk_log: str) -> None:
    """An empty risk log and a database with its tables, where the folder has none: the jobs read tables a new file does not have. Nothing held is overwritten."""
    log = folder / risk_log
    log.parent.mkdir(parents=True, exist_ok=True)
    if not log.exists():
        log.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
    init_db(folder / DEFAULT_DB_PATH)  # applies only what is not applied yet


def _forget(settings: Path, environ: MutableMapping[str, str]) -> None:
    """Take out what was loaded from `settings`: an instance's sign-ins are those of the file it names, which may be another agent's, and a value
    already set would otherwise win over it (the main agent's Azure DevOps token over the one the instance names)."""
    for name, value in dotenv_values(settings).items():
        if value is not None and environ.get(name) == value:
            del environ[name]


def _project_list(text: str) -> str:
    """The projects a setting names, never "*"."""
    return ",".join(p for p in (q.strip() for q in text.split(",")) if p and p != "*")


def enter(folder: str | Path, environ: MutableMapping[str, str] | None = None, *, main_settings: Path = _MAIN_SETTINGS) -> Path:
    """Become the instance in `folder`: take its settings into the environment over the main ones, move into the folder and prepare its data."""
    environ = os.environ if environ is None else environ
    path = Path(folder).resolve()
    settings = path / ".env"
    if not settings.is_file():
        raise InstanceRefused(f"there is no settings file at {settings}")
    own = {name: value or "" for name, value in dotenv_values(settings, interpolate=False).items()}
    named = own.pop(BASE, "")
    base = (path / named).resolve()
    if not named or not base.is_file():
        raise InstanceRefused(f"{settings} must name the main settings file in {BASE}")
    _forget(main_settings, environ)
    for name, value in dotenv_values(base).items():
        if value is not None:
            environ.setdefault(name, value)
    environ.update({**_ITS_OWN, **_WHAT_IT_DOES, ENV_INSTANCE_FOLDER: str(path), **own})
    if "PM_AUTO_SAVE_REPORTS_FOR" not in own:  # the main agent's list names its channels; an instance saves the drafts for its own
        environ["PM_AUTO_SAVE_REPORTS_FOR"] = ",".join(own_channels(environ))
    if "PM_JIRA_COMMENT_PROJECTS" not in own:  # an approved comment may go on the instance's own project, never on the main agent's list
        environ["PM_JIRA_COMMENT_PROJECTS"] = _project_list(environ["PM_JIRA_PROJECTS"])
    if "PM_AZURE_DEVOPS_COMMENT_PROJECTS" not in own:  # the same for Azure DevOps: only a project its own file names
        environ["PM_AZURE_DEVOPS_COMMENT_PROJECTS"] = _project_list(own.get("AZURE_DEVOPS_PROJECT", ""))
    if "PM_CHAT_CHANGE_PROJECTS" not in own:  # a person on the project may ask in the channel for its tickets to be moved: its own project only
        project = own.get("AZURE_DEVOPS_PROJECT", "") if environ.get("PM_TRACKER") == "azure_devops" else environ["PM_JIRA_PROJECTS"]
        environ["PM_CHAT_CHANGE_PROJECTS"] = _project_list(project)
    if environ.get("PM_TRACKER") == "azure_devops":
        try:
            ensure_mapping(path, environ)
        except AzureDevOpsError as error:
            raise InstanceRefused(str(error)) from error
    os.chdir(path)
    prepare_data(path, environ["PM_RISK_LOG_CSV"])
    return path


def entered(argv: list[str] | None = None) -> argparse.ArgumentParser:
    """The `--instance` option, to be a parent of a script's parser. When it is given the instance is entered at once, before the script reads any
    setting. Raises InstanceRefused."""
    option = argparse.ArgumentParser(add_help=False)
    option.add_argument("--instance", metavar="FOLDER", help="run one project's own P2 from FOLDER, with its settings and data (DEB makes these; see pm.instance)")
    named = option.parse_known_args(argv)[0].instance
    if named:
        enter(named)
    return option
