"""The settings of the second P2, the one that reads Azure DevOps beside the Jira one (docs/second_tracker.md).

Its .env is made from the first P2's: only the settings named here are copied, the ones that keep the two apart are written fixed, and everything else
(the Jira login, the Supabase address, the card API key) is left behind, so the second P2 cannot read or write what belongs to the first. Values are
never printed: callers get names only.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values

from pm.risklog.csv_store import COLUMNS
from pm.storage.db import DEFAULT_DB_PATH, init_db

RISK_LOG = "data/risk_log_azure_devops.csv"
DEFAULT_CHANNEL = "p1-agent-test"  # on Colombo time, the day in which the proof-of-concept data moves

COPIED = (
    "LLM_PROVIDER", "AWS_REGION", "BEDROCK_MODEL_ID", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "OLLAMA_MODEL", "OLLAMA_TIMEOUT_SECONDS",
    "AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_PAT", "AZURE_DEVOPS_PROJECT",
    "TEAMS_PUBLISHER_MODE", "POWER_AUTOMATE_FLOW_URL", "PM_APPROVER_IDS", "PM_AUTO_APPROVE", "PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN",
    "PM_WEEKLY_REPORT", "PM_WEEKLY_REPORT_AT", "PM_WEEKLY_REPORT_TZ",
    "PM_CHANNEL_REPOS",  # the commits the chat part of a morning brief shows
)
REQUIRED = ("AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_PAT", "AZURE_DEVOPS_PROJECT", "POWER_AUTOMATE_FLOW_URL", "PM_APPROVER_IDS")


class SetupRefused(Exception):
    """Nothing was written, with the reason in words (never a value)."""


def fixed_settings(channel: str = DEFAULT_CHANNEL) -> dict[str, str]:
    return {
        "PM_TRACKER": "azure_devops",
        "PM_TRACKER_ONLY": "1",
        "PM_MORNING_FROM_TRACKER": "1",
        "PM_EVENING_FROM_TRACKER": "1",
        "PM_MESSAGE_LABEL": "[Azure DevOps]",
        "PM_CHANNEL_BRIEFS": channel,
        "PM_RISK_LOG_CSV": RISK_LOG,
        "PM_SUPABASE_MIRROR": "0",
        "PM_RISK_LOG_SYNC": "0",
    }


def instance_settings(source: dict[str, str | None], channel: str = DEFAULT_CHANNEL) -> dict[str, str]:
    """The second P2's settings from the first's. Raises SetupRefused naming any setting it needs and the source lacks."""
    missing = [name for name in REQUIRED if not (source.get(name) or "").strip()]
    if missing:
        raise SetupRefused(f"the source settings have no value for: {', '.join(missing)}")
    copied = {name: source[name] for name in COPIED if (source.get(name) or "").strip()}
    return {**copied, **fixed_settings(channel)}


def _line(name: str, value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("'", "\\'")  # single quotes: nothing in a key or an address is expanded or read as a comment
    return f"{name}='{escaped}'\n"


def write_instance(source_env: Path, folder: Path, channel: str = DEFAULT_CHANNEL) -> list[str]:
    """Write folder/.env (readable by its owner only), an empty risk log and an empty database with its tables (the jobs read tables a new file does not have; the
    first P2's were made when it was seeded). Never overwrites a .env, a risk log or what a database holds. Returns the names written."""
    target = folder / ".env"
    if not source_env.is_file():
        raise SetupRefused(f"there is no settings file at {source_env}")
    if target.exists():
        raise SetupRefused(f"{target} already exists; it is left as it is")
    settings = instance_settings(dotenv_values(source_env), channel)
    risk_log = folder / RISK_LOG
    risk_log.parent.mkdir(parents=True, exist_ok=True)
    if not risk_log.exists():
        risk_log.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
    init_db(folder / DEFAULT_DB_PATH)  # applies only what is not applied yet
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.writelines(_line(name, value) for name, value in settings.items())
    return list(settings)
