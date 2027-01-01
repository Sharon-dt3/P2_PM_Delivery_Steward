#!/usr/bin/env python3
"""How often a ticket request in chat is read correctly, by the real model.

Every case in eval/accuracy/ticket_requests.yaml goes through the real code (pm.chatchanges) and the model named in .env, against a
made-up ticket board: nothing reaches Jira, Azure DevOps or Teams, and nothing outside a temporary folder is written. Model calls cost
money. Exits 1 when any case is wrong.

Usage:
    uv run python scripts/accuracy_ticket_requests.py
    uv run python scripts/accuracy_ticket_requests.py --repeat 3
"""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from datetime import timedelta
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SCRATCH = Path(tempfile.mkdtemp(prefix="pm-accuracy-"))
# Set before the first import: importing the model gateway loads .env, which never replaces what is already set.
os.environ.update({"TEAMS_PUBLISHER_MODE": "mock", "POWER_AUTOMATE_FLOW_URL": "", "PM_SUPABASE_MIRROR": "0", "SUPABASE_DB_URL": "",
                   "PM_RISK_LOG_SYNC": "0", "PM_RISK_LOG_CSV": str(_SCRATCH / "risks.csv"), "PM_CHAT_CLAIMS_DIR": str(_SCRATCH / "claims"),
                   "DEB_KILL_SWITCH_FILE": str(_SCRATCH / "kill-switch")})
for _path in (_REPO_ROOT / "src", _REPO_ROOT.parent / "P3_Agents" / "src", _REPO_ROOT / "packages" / "spine" / "src", _REPO_ROOT / "tests" / "unit"):
    sys.path.insert(0, str(_path))

import yaml
from spine.llm.gateway import LLMGateway, LLMGatewayError
from test_chat_changes import CHANNEL, NOW, MovingJira, chat
from test_jira_tracker import issue
from test_jira_tracker import tracker as jira_tracker

from pm.chatchanges.job import run_chat_change_tick
from pm.storage.db import init_db

CASES = _REPO_ROOT / "eval" / "accuracy" / "ticket_requests.yaml"
BOARD = {"RSA-1": "To Do", "RSA-2": "To Do"}
OFFERED = ("To Do", "In Progress", "In Review", "Blocked", "Done")


class Model(LLMGateway):
    """Remembers a call that was not answered: the code under test only logs it, which would read as a wrong answer."""

    refused: LLMGatewayError | None = None

    def generate(self, *args, **kwargs):
        try:
            response = super().generate(*args, **kwargs)
        except LLMGatewayError as exc:
            Model.refused = exc
            raise
        if response.degraded:  # the local model stood in, so nothing here would be a result for Claude
            Model.refused = LLMGatewayError("the local model answered in Claude's place")
        return response


def outcome(case: dict, folder: Path, calls: Path) -> tuple[dict[str, str], list[str]]:
    """Post the case's message in an empty channel. Returns the tickets that moved and the replies."""
    start = {**BOARD, **case.get("start", {})}
    fake = MovingJira([issue(key, status=status) for key, status in start.items()], offers=OFFERED)
    tracker = jira_tracker(fake, change_projects=("RSA",))
    db, database, replies = folder / "pm.db", folder / "p1.db", []
    init_db(db)
    chat(database, *([("m0", case["after"], None, -5)] if "after" in case else []))
    gateway = Model(provider="bedrock", cache_dir=folder / "cache", call_log_path=calls)  # a cache of its own, so a repeat asks the model again

    def look(minutes: int) -> None:
        run_chat_change_tick(CHANNEL, db_path=db, tracker=tracker, database=database, gateway=gateway, live=True,
                             send_reply=lambda channel, under, text: replies.append(text), now=NOW + timedelta(minutes=minutes))

    look(0)  # start watching
    chat(database, ("m1", case["say"], "m0" if "after" in case else None, 1))
    look(2)
    return {key: fake.status(key) for key, before in start.items() if fake.status(key) != before}, replies


def wrong(case: dict, moves: dict[str, str], replies: list[str]) -> str:
    """What is wrong with an outcome, or nothing."""
    if moves != case.get("moves", {}):
        return f"moved {moves or 'nothing'}"
    if case.get("silent") and replies:
        return f"replied: {replies[0][:80]}"
    if not case.get("silent") and not replies:
        return "did not reply"
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repeat", type=int, default=1, help="ask every case this many times; a case passes only if all are right")
    repeat = max(1, parser.parse_args().repeat)
    cases, calls = yaml.safe_load(CASES.read_text(encoding="utf-8"))["cases"], _SCRATCH / "llm_calls.jsonl"
    failed = 0
    for number, case in enumerate(cases, 1):
        problems = []
        for turn in range(repeat):
            folder = _SCRATCH / f"case-{number}-{turn}"
            folder.mkdir()
            os.environ["PM_CHAT_CLAIMS_DIR"] = str(folder / "claims")
            if problem := wrong(case, *outcome(case, folder, calls)):
                problems.append(problem)
            if Model.refused:
                print(f"Stopped: Claude on Bedrock did not answer. Check the model settings in .env.\n{str(Model.refused)[:200]}")
                return 1
        failed += bool(problems)
        note = f"  <- {problems[0]} ({len(problems)} of {repeat})" if problems else ""
        print(f"{'FAIL' if problems else 'ok  '} {number:>2}. {case['say']}{note}")
    print(f"\n{len(cases) - failed} of {len(cases)} right, each asked {repeat} time(s), answered by Claude on Bedrock")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
