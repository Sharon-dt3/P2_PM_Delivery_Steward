"""
Wiring for the chat dependency -- NOT a new adapter implementation.

D11's own scope line is explicit: this agent inherits P1's Teams reader
and publisher outright, with zero new code. Every class used below --
MockTeamsReader, LogPublisher, ScopedTeamsReader, and the TeamsReader/
TeamsPublisher interfaces themselves -- is imported from p1/spine
unchanged. The only thing this module adds is telling those already-
parameterized constructors where THIS repo's copies of things live, the
same kind of config wiring p1.adapters.factory itself does from
environment variables. Nothing here subclasses or reimplements
TeamsReader/TeamsPublisher.

Why not just call p1.adapters.factory.get_teams_reader() directly?
Because that function's own MockTeamsReader.from_fixtures() call takes
no arguments, defaulting to a cwd-relative "seed/fixtures" -- correct
from inside the P3_Agents repo itself, but this repo's own cwd has no
such directory (this repo's own src/pm/seed/fixtures/ holds the P1
OutcomeRecord fixtures, not Teams messages -- see
src/pm/seed/build.py's own docstring on why channel messages are reused
from P1's fixture rather than re-seeded here). P1's own fixtures_dir
parameter already supports pointing elsewhere; get_teams_reader() below
supplies that argument explicitly rather than reimplementing
MockTeamsReader or duplicating P1's fixture data into this repo.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx
from p1.adapters.teams_publisher import TeamsPublisher
from p1.adapters.teams_publisher_mock import LogPublisher
from p1.adapters.teams_reader import TeamsReader
from p1.adapters.teams_reader_mock import MockTeamsReader
from p1.governance.scope_gate import ScopedTeamsReader

from pm.storage.db import DEFAULT_DB_PATH

# Both repos are expected to stay checked out as siblings on disk (see
# this repo's own pyproject.toml [tool.uv.sources] comment) --
# overridable via the P1_REPO_ROOT environment variable for anyone who
# checks them out differently.
_REPO_ROOT = Path(__file__).resolve().parents[3]  # .../P2_PM_Delivery_Steward
_DEFAULT_P1_REPO_ROOT = _REPO_ROOT.parent / "P3_Agents"
P1_REPO_ROOT = Path(os.environ.get("P1_REPO_ROOT", str(_DEFAULT_P1_REPO_ROOT)))
P1_FIXTURES_DIR = P1_REPO_ROOT / "seed" / "fixtures"

DEFAULT_LOG_PATH = Path("data/outbound_log.jsonl")
CHANNEL_REPLY = "channel_reply"

# The flow's address carries its signature, and httpx logs whole addresses: it is taken out of what is logged.
_SIGNATURE = re.compile(r"""(?<=sig=)[^&\s'"<>]+""", re.IGNORECASE)


def _hide_signature(record: logging.LogRecord) -> bool:
    message = record.getMessage()
    if _SIGNATURE.search(message):
        record.msg, record.args = _SIGNATURE.sub("<hidden>", message), ()
    return True


logging.getLogger("httpx").addFilter(_hide_signature)


def reply_in_thread(channel_id: str, message_id: str, content: str, *, transport: httpx.BaseTransport | None = None) -> None:
    """A reply under a channel message, through the same posting flow (its channel_reply branch). Written here because the copy of P1's
    publisher this agent has installed predates replies. "mock" writes it to the outbound log, as every other message is."""
    if os.environ.get("TEAMS_PUBLISHER_MODE", "mock") != "power_automate":
        log = Path(os.environ.get("TEAMS_PUBLISHER_LOG_PATH") or DEFAULT_LOG_PATH)
        log.parent.mkdir(parents=True, exist_ok=True)
        entry = {"action_type": CHANNEL_REPLY, "target": channel_id, "message_id": message_id, "content": content,
                 "logged_at": datetime.now(timezone.utc).isoformat()}
        with log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        return
    flow_url = os.environ.get("POWER_AUTOMATE_FLOW_URL")
    if not flow_url:
        raise RuntimeError("TEAMS_PUBLISHER_MODE=power_automate requires POWER_AUTOMATE_FLOW_URL")
    team = os.environ.get("PM_TEAMS_TEAM_ID", "").strip()
    body = {"action_type": CHANNEL_REPLY, "target": channel_id, "content": content, "message_id": message_id} | ({"team_id": team} if team else {})
    try:
        with httpx.Client(timeout=10, transport=transport) as client:
            response = client.post(flow_url, json=body)
    except httpx.HTTPError as exc:  # its own message can carry the address
        raise RuntimeError(f"could not reach the Power Automate flow ({type(exc).__name__})") from None
    if response.status_code >= 400:
        raise RuntimeError(f"the Power Automate flow answered HTTP {response.status_code}")


def get_teams_reader(
    *,
    allowlisted_channel_ids: list[str] | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
) -> TeamsReader:
    """P1's own MockTeamsReader, pointed at P1's real fixture data
    (P1_FIXTURES_DIR), wrapped in P1's own ScopedTeamsReader gate --
    exactly the posture p1.adapters.factory.get_teams_reader() takes,
    just wired for this repo's own paths. allowlisted_channel_ids
    defaults to this repo's own seeded channel (src/pm/seed/build.py's
    CHANNEL_ID) since this repo has no config/channels/*.yaml of its
    own -- that's P1's own scope-gate config surface, not duplicated
    here."""
    from pm.seed.build import CHANNEL_ID

    reader = MockTeamsReader.from_fixtures(fixtures_dir=P1_FIXTURES_DIR)
    channel_ids = allowlisted_channel_ids if allowlisted_channel_ids is not None else [CHANNEL_ID]
    return ScopedTeamsReader(reader, channel_ids, db_path=str(db_path))


def get_teams_publisher(log_path: str | Path | None = None, *, team_id: str = "") -> TeamsPublisher:
    """Chosen by TEAMS_PUBLISHER_MODE exactly as P1's own factory chooses it:
    "mock" (the default) is P1's LogPublisher, logging to this repo's own
    data/outbound_log.jsonl (or log_path, or TEAMS_PUBLISHER_LOG_PATH) so each
    repo keeps its own inspectable outbound log; "power_automate" is P1's
    PowerAutomateTeamsPublisher against POWER_AUTOMATE_FLOW_URL. Choosing the
    real one does not by itself allow a post: nothing is posted except through
    an approved proposal (pm.approval.service).

    team_id, or else PM_TEAMS_TEAM_ID, names the team of the channel posted to; it is set for a project whose channel is not in the posting flow's
    own team."""
    mode = os.environ.get("TEAMS_PUBLISHER_MODE", "mock")

    if mode == "mock":
        resolved = log_path or os.environ.get("TEAMS_PUBLISHER_LOG_PATH") or DEFAULT_LOG_PATH
        return LogPublisher(log_path=resolved)
    if mode == "power_automate":
        from p1.adapters.teams_publisher_power_automate import (
            PowerAutomateTeamsPublisher,
        )

        flow_url = os.environ.get("POWER_AUTOMATE_FLOW_URL")
        if not flow_url:
            raise RuntimeError("TEAMS_PUBLISHER_MODE=power_automate requires POWER_AUTOMATE_FLOW_URL")
        team = team_id or os.environ.get("PM_TEAMS_TEAM_ID", "").strip()
        return PowerAutomateTeamsPublisher(flow_url=flow_url, **({"team_id_for": lambda _channel: team} if team else {}))
    raise ValueError(f"Unknown TEAMS_PUBLISHER_MODE: {mode!r}")
