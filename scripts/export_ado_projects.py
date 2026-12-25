#!/usr/bin/env python3
"""Write the list of the organisation's Azure DevOps projects, from which DEB makes an instance for each new one.

  uv run python scripts/export_ado_projects.py --settings ../P2_PM_Delivery_Steward_azdo/.env --out data/ado_projects.json

DEB runs this every hour. It only reads Azure DevOps.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _path in (_REPO_ROOT / "src", _REPO_ROOT.parent / "P3_Agents" / "src", _REPO_ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))

from dotenv import dotenv_values

from pm.adapters.azure_devops_mapping import AzureDevOpsError
from pm.azure_devops_discovery import list_projects, write_project_list


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Write the list of Azure DevOps projects.")
    parser.add_argument("--settings", required=True, help="the .env that holds AZURE_DEVOPS_ORG_URL and AZURE_DEVOPS_PAT")
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    try:
        names = list_projects({name: value or "" for name, value in dotenv_values(args.settings).items()})
    except AzureDevOpsError as error:
        print(f"The list of projects was not written: {error}.")
        return 1
    write_project_list(names, Path(args.out))
    print(f"{len(names)} project(s) written.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
