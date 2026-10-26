#!/usr/bin/env python3
"""Read-only check of P2's Jira tracker against a real Jira. Prints what P2 would read; changes nothing in Jira and nothing in P2.

  uv run python scripts/check_jira_tracker.py --projects RSA
  uv run python scripts/check_jira_tracker.py --projects RSA,BA --env-file ../P3_Agents/.env

Needs JIRA_BASE_URL, JIRA_EMAIL and JIRA_API_TOKEN (in P2's .env, or in the file named by --env-file) and the project keys (--projects, or PM_JIRA_PROJECTS).
It shows how many items P2 would see, every Jira status in use and whether the table in config/jira_status_map.yaml maps it (an unmapped one would appear in
P2's brief as UNMAPPED), the sprints, the roster, and one sample item with its status history. No token is ever printed.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT.parent / "P3_Agents" / "src"))
sys.path.insert(0, str(_ROOT / "packages" / "spine" / "src"))

from dotenv import dotenv_values

from pm.adapters.jira_tracker import JiraError, JiraTracker, JiraTrackerSettings


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only check of P2's Jira tracker.")
    parser.add_argument("--projects", help="comma-separated Jira project keys (default: PM_JIRA_PROJECTS)")
    parser.add_argument("--env-file", help="read the Jira settings from this .env file (default: P2's own .env)")
    parser.add_argument("--status-map", help="a status table to use instead of config/jira_status_map.yaml")
    args = parser.parse_args(argv)

    env = dict(os.environ)
    env.update({k: v for k, v in dotenv_values(args.env_file or _ROOT / ".env").items() if v})
    if args.projects:
        env["PM_JIRA_PROJECTS"] = args.projects
    if args.status_map:
        env["PM_JIRA_STATUS_MAP"] = args.status_map
    try:
        settings = JiraTrackerSettings.from_env(env)
        tracker = JiraTracker(settings)
        items = tracker.list_items()
        in_use = tracker.status_names_in_use()
        sprints = tracker.list_sprints()
        people = tracker.list_assignees()
    except JiraError as exc:
        print(f"FAILED, nothing read: {exc}")
        return 1

    keys = tracker.project_keys()
    shown = f"all {len(keys)} projects the account can see ({', '.join(keys)})" if settings.projects == ("*",) else f"projects {', '.join(keys)}"
    print(f"Jira {settings.base_url}, {shown}: {len(items)} items, {len(sprints)} sprints, {len(people)} people on the roster")
    print("\nStatuses in use, and what P2 makes of them:")
    unmapped = 0
    for name, count in in_use.items():
        mapped = settings.status_map.apply(name)
        shown = mapped if settings.status_map.is_mapped(name) else "UNMAPPED (shown with its raw value; add it to the table if it should map)"
        unmapped += 0 if settings.status_map.is_mapped(name) else count
        print(f"  {count:>5}  {name!r:32} -> {shown}")
    print(f"  {unmapped} of {len(items)} items are in a status the table does not map.")
    print("\nSprints:" + ("" if sprints else " none (no Jira Software, or no dated sprint)"))
    for s in sprints[-5:]:
        print(f"  {s.id}  {s.display_name}  {s.start_date} to {s.end_date}")
    with_sprint = sum(1 for i in items if i.sprint_id != "none")
    print(f"  {with_sprint} of {len(items)} items are in a sprint.")
    blocked = [i for i in items if i.status == "blocked"]
    print(f"\nBlocked items: {len(blocked)}" + "".join(f"\n  {i.id} blocked since {i.blocked_since}: {i.title[:60]}" for i in blocked[:5]))
    moved = next((i for i in items if tracker.list_transitions(i.id)), None)
    if moved:
        print(f"\nSample history, {moved.id} ({moved.title[:50]}):")
        for m in tracker.list_transitions(moved.id)[:6]:
            print(f"  {m.changed_at[:16]}  {m.from_status} -> {m.to_status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
