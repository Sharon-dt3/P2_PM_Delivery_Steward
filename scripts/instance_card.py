#!/usr/bin/env python3
"""A card's button press for one project's own P2, run by the card service (pm.api.instance_cards).

    uv run python scripts/instance_card.py --instance instances/<id> action   < {"body": {...}, "user": "<who pressed>"}

The instance is entered first, so the approvers, the risk log and the database are its own, and the press goes through the same
handler as the service's own cards. Prints the answer as one line of JSON.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_P1_REPO_ROOT = _REPO_ROOT.parent / "P3_Agents"
for _path in (_REPO_ROOT / "src", _P1_REPO_ROOT / "src", _REPO_ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))

from pm.adapters.teams import get_teams_publisher
from pm.approval import cards, service
from pm.instance import InstanceRefused, entered


def main(argv: list[str] | None = None) -> int:
    try:
        instance = entered(argv)  # first: everything read after this is the instance's
    except InstanceRefused as error:
        print(f"{error}. Nothing was done.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0], parents=[instance])
    parser.add_argument("command", choices=["action"])
    if not parser.parse_args(argv).instance:
        parser.error("--instance is required: the service's own proposals are decided by the service")
    sent = json.load(sys.stdin)
    answer = cards.handle_card_action(
        sent["body"], authenticated_user_id=sent.get("user"), publisher=get_teams_publisher(),
        policy=service.load_approval_policy(), db_path=os.environ["PM_DB_PATH"],
    )
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
