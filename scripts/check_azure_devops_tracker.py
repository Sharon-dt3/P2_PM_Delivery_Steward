#!/usr/bin/env python3
"""Read-only check of P2's Azure DevOps tracker against a real Azure DevOps. Prints what P2 would read; changes nothing in Azure DevOps and nothing in P2.

  uv run python scripts/check_azure_devops_tracker.py
  uv run python scripts/check_azure_devops_tracker.py --projects "Field Service Portal" --env-file ../P3_Agents_azdo/.env

Needs AZURE_DEVOPS_ORG_URL, AZURE_DEVOPS_PAT (the read-only token) and AZURE_DEVOPS_PROJECT (in P2's .env, or in the file named by --env-file), and the project's
a mapping file in config/azure_devops/ for each project (docs/azure_devops_mapping.md). It shows how many items P2 would see and how long reading them took, every Azure DevOps state in use and whether the
table maps it (an unmapped one would appear in P2's brief as UNMAPPED), the sprints, the roster, how many items carry the field each of the PRD's 15 attributes is read
from (a field no item carries is probably misnamed in the mapping file), what rebuilding a morning state would cost in requests, and one sample item with its history and its 15 attributes resolved.
No token is ever printed.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_ROOT / "src"))
sys.path.insert(0, str(_ROOT.parent / "P3_Agents" / "src"))
sys.path.insert(0, str(_ROOT / "packages" / "spine" / "src"))

from dotenv import dotenv_values

from pm.adapters.azure_devops_mapping import (
    AzureDevOpsError,
    AzureDevOpsTrackerSettings,
)
from pm.adapters.azure_devops_tracker import AzureDevOpsTracker


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Read-only check of P2's Azure DevOps tracker.")
    parser.add_argument("--projects", help="comma-separated project names (default: AZURE_DEVOPS_PROJECT)")
    parser.add_argument("--env-file", help="read the Azure DevOps settings from this .env file (default: P2's own .env)")
    parser.add_argument("--mapping-dir", help="the folder of mapping files to use instead of config/azure_devops/")
    args = parser.parse_args(argv)

    env = dict(os.environ)
    env.update({k: v for k, v in dotenv_values(args.env_file or _ROOT / ".env").items() if v})
    if args.projects:
        env["AZURE_DEVOPS_PROJECT"] = args.projects
    if args.mapping_dir:
        env["PM_AZURE_DEVOPS_MAPPING_DIR"] = args.mapping_dir
    try:
        settings = AzureDevOpsTrackerSettings.from_env(env)
        tracker = AzureDevOpsTracker(settings)
        started = time.monotonic()
        items = tracker.list_items()
        seconds = time.monotonic() - started
        in_use = tracker.status_names_in_use()
        sprints = tracker.list_sprints()
        people = tracker.list_assignees()
        coverage = tracker.attribute_coverage()
        moved = next((i for i in items if tracker.list_transitions(i.id)), None)
        history = tracker.list_transitions(moved.id) if moved else []
        sample_item = moved or (items[0] if items else None)
        attributes = tracker.attributes_of(sample_item.id) if sample_item else {}
    except AzureDevOpsError as exc:
        print(f"FAILED, nothing read: {exc}")
        return 1

    print(f"Azure DevOps {settings.organization_url}, projects {', '.join(settings.projects)}: {len(items)} items read in {seconds:.1f}s, {len(sprints)} sprints, {len(people)} people on the roster")
    if tracker.roster_note:
        print(f"  note: {tracker.roster_note}")
    for project in settings.projects:
        mapping = settings.mappings[project]
        prefix = mapping.id_prefix
        mine = [i for i in items if i.id.startswith(f"{prefix}-")]
        print(f"\n== {project}: {len(mine)} items; ids are written {prefix}-<number>; work item types read as items: {', '.join(mapping.work_types)}")

        print("\nStates in use, and what P2 makes of them:")
        unmapped = 0
        for name, count in in_use[project].items():
            known = mapping.statuses.is_mapped(name)
            shown = mapping.statuses.apply(name) if known else "UNMAPPED (shown with its raw value; add it to the table if it should map)"
            unmapped += 0 if known else count
            print(f"  {count:>5}  {name!r:32} -> {shown}")
        print(f"  {unmapped} of {len(mine)} items are in a state the table does not map.")

        project_sprints = [s for s in sprints if s.id.split("\\")[0] == project]
        print("\nSprints:" + ("" if project_sprints else " none (no dated iteration in the project)"))
        for s in project_sprints[-5:]:
            print(f"  {s.display_name}  {s.start_date} to {s.end_date}   (id {s.id})")
        print(f"  {sum(1 for i in mine if i.sprint_id != 'none')} of {len(mine)} items are in a sprint.")

        print("\nThe PRD's 15 attributes, and how many items carry the field each is read from:")
        for attribute, found in coverage[project].items():
            source = mapping.attributes[attribute]
            if found is None:
                print(f"  {attribute:22} {source.kind}")
            else:
                warn = "   <- no item carries it: is the field name right?" if found == 0 and mine else ""
                unit = f" in {source.unit}" if source.unit else ""
                print(f"  {attribute:22} {source.reference_name:42} {found:>5} of {len(mine)}{unit}{warn}")

    blocked = [i for i in items if i.status == "blocked"]
    print(f"\nBlocked items: {len(blocked)}" + "".join(f"\n  {i.id} blocked since {i.blocked_since}: {i.title[:60]}" for i in blocked[:5]))
    print(f"\nRebuilding a morning state reads the history of each item: {len(items)} requests (one per item), after the {len(items) // 200 + 1} batch read(s) above.")
    if moved:
        print(f"\nSample history, {moved.id} ({moved.title[:50]}):")
        for m in history[:6]:
            print(f"  {m.changed_at[:16]}  {m.from_status} -> {m.to_status}")
    if sample_item:
        print(f"\nThe 15 attributes of {sample_item.id}, resolved (value, then where it came from):")
        for name, found in attributes.items():
            note = f"   <- {found.reason}" if found.reason else ""
            value = f"{found.value} {found.unit}" if found.unit and found.value is not None else str(found.value)
            print(f"  {name:22} {value:30.30} {found.source}{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
