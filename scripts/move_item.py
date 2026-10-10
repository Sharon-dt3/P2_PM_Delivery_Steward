#!/usr/bin/env python3
"""Change one tracker item's status by hand, with checks and an audit record. Nothing here guesses: you name the item and the status.

  --id ITEM      the item, like PM-031
  --to STATUS    backlog, in_progress, blocked, in_review or done
  --by WHO       recorded in the audit log as who did it (default: operator)
  --db PATH      the database (default data/pm.db)
  --dry-run      run every check on a copy of the database and change nothing

It is a real move: the tracker records a transition with its time, so the end-of-day tracker delta and the weekly report report it, each with the item cited.

Usage:
    uv run python scripts/move_item.py --id PM-031 --to in_progress --by sharon --dry-run
    uv run python scripts/move_item.py --id PM-031 --to in_progress --by sharon
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_P1_REPO_ROOT = _REPO_ROOT.parent / "P3_Agents"
for _path in (_REPO_ROOT / "src", _P1_REPO_ROOT / "src", _REPO_ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))

from pm.storage.db import DEFAULT_DB_PATH
from pm.tracker_admin import TrackerAdminRefused, move_status


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--id", required=True, dest="item_id")
    parser.add_argument("--to", required=True, dest="to_status")
    parser.add_argument("--by", default="operator")
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    db, scratch = args.db, None
    if args.dry_run:  # the real checks, run on a copy, so what is said is what would happen
        if not Path(args.db).is_file():
            print(f"not done: there is no database at {args.db}")
            return 1
        scratch = tempfile.TemporaryDirectory(prefix="pm_move_item_")
        db = str(Path(scratch.name) / "copy.db")
        shutil.copyfile(args.db, db)
    try:
        change = move_status(db, args.item_id, args.to_status, by=args.by)
    except TrackerAdminRefused as exc:
        print(f"not done: {exc}")
        return 1
    finally:
        if scratch:
            scratch.cleanup()
    print(f"{'dry run, nothing changed: would move' if args.dry_run else 'moved'} {change.item_id}: {change.from_status} -> {change.to_status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
