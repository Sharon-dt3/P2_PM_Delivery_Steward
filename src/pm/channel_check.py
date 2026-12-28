"""The command behind scripts/pm_test_message.py: show that a channel can receive an instance's posts before the instance goes live there.

It posts one clearly labelled line with the real publisher (a test that only logged would show nothing), prints one JSON line saying whether it was
accepted, and ends with 0 when it was. It reads the instance's settings and writes nothing of its database.
"""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from pm.adapters.teams import get_teams_publisher
from pm.instance import InstanceRefused, entered
from pm.standard_interface import apply_mode

LABEL = "[DEB test message - {stamp}] A check that this channel can receive posts from the Project Management agent. No action needed."
ACCEPTED = "The test message was sent. Look in the channel to see that it arrived."
NO_CHANNEL = "A channel id is needed, on one line."


def _said(ok: bool, said: str) -> int:
    print(json.dumps({"ok": ok, "said": said}))
    return 0 if ok else 1


def main(
    argv: list[str] | None = None,
    *,
    publisher_factory: Callable[..., Any] = get_teams_publisher,
    now_fn: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
) -> int:
    try:
        instance = entered(argv)
    except InstanceRefused as error:
        return _said(False, f"The test message was not sent: {error}.")
    parser = argparse.ArgumentParser(description="Post one labelled test line to a Teams channel.", parents=[instance])
    parser.add_argument("--channel", required=True)
    parser.add_argument("--team", default="", help="the channel's team, when it is not the posting flow's own")
    args = parser.parse_args(argv)
    channel = args.channel.strip()
    if not channel or any(character.isspace() for character in channel):
        return _said(False, NO_CHANNEL)
    apply_mode("live")
    try:
        team = {"team_id": args.team.strip()} if args.team.strip() else {}
        publisher_factory(**team).post_channel_message(channel, LABEL.format(stamp=now_fn().strftime("%Y-%m-%d %H:%M UTC")))
    except Exception as error:  # noqa: BLE001 - whatever went wrong is said in words; the publishers already hide addresses
        return _said(False, f"The test message was not sent. {error}"[:400])
    return _said(True, ACCEPTED)
