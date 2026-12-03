#!/usr/bin/env python3
"""Remove the seeded sample data, and anything else not from the real tracker, from this P2 (docs/removing_sample_data.md). Run it in P2's folder.

  uv run python scripts/remove_sample_data.py                       show what would be removed and kept; change nothing
  uv run python scripts/remove_sample_data.py --apply --as WHO      back up, then remove

The kept risks are written to data/risk_log_<tracker>.csv and PM_RISK_LOG_CSV is added to .env; restart P2's processes afterwards.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _path in (_ROOT / "src", _ROOT.parent / "P3_Agents" / "src", _ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))

from pm.adapters.tracker_factory import tracker_kind
from pm.risklog.csv_store import live_risk_log_path
from pm.sample_cleanup import CleanupRefused, apply, make_plan

SETTING = "PM_RISK_LOG_CSV"


def _show(plan) -> None:
    print("Risk log entries KEPT (about a real ticket):")
    for r in plan.kept_risks:
        print(f"  {r.id}  {r.related_item_id}  {r.title[:70]}")
    print(f"Risk log entries REMOVED ({len(plan.removed_risks)}):")
    for r in plan.removed_risks:
        print(f"  {r.id}  {r.related_item_id or '-':8} {r.title[:70]}")
    print("Database rows removed: " + (", ".join(f"{name} {count}" for name, count in plan.rows.items()) or "none"))
    print(f"Stored snapshots: {len(plan.drop_snapshots)} removed, {len(plan.strip_snapshots)} cleaned of sample commits and chat")
    print(f"Waiting proposals rejected ({len(plan.reject)}):")
    for proposal_id, kind, about in plan.reject:
        print(f"  {proposal_id[:8]}  {kind}  {about}")


def main(argv: list[str] | None = None, *, folder: Path = _ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="remove, after backing up (default: only show)")
    parser.add_argument("--as", dest="approver", help="with --apply: who is rejecting the waiting proposals")
    parser.add_argument("--db", default=str(folder / "data" / "pm.db"))
    args = parser.parse_args(argv)
    if args.apply and not args.approver:
        parser.error("--apply needs --as WHO")
    old_log = live_risk_log_path()
    try:
        plan = make_plan(args.db, old_log)
        _show(plan)
        if not args.apply:
            print("\nNothing was changed. Run again with --apply --as WHO to do this.")
            return 0
        new_log = folder / "data" / f"risk_log_{tracker_kind()}.csv"
        saved = apply(plan, db_path=args.db, risk_log_path=old_log, new_risk_log=new_log, backup_folder=folder / "data" / "backups", approver=args.approver)
    except CleanupRefused as refused:
        print(f"Stopped: {refused}")
        return 1
    env = folder / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    lines = [line for line in text.splitlines() if not line.startswith(f"{SETTING}=")]
    env.write_text("\n".join([*lines, f"{SETTING}={new_log.relative_to(folder)}"]) + "\n", encoding="utf-8")
    print(f"\nDone. Backup: {saved}\nRisk log now: {new_log} (set as {SETTING} in .env). Restart P2's processes so they read it.")
    return 0


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(_ROOT / ".env")
    os.chdir(_ROOT)
    raise SystemExit(main())
