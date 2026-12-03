#!/usr/bin/env python3
"""Make the settings of the second P2, the Azure DevOps one, from the first P2's .env (docs/second_tracker.md). Run it in the second P2's folder.

  uv run python scripts/setup_azure_devops_instance.py --from ../P2_PM_Delivery_Steward/.env

Writes .env here and an empty risk log. Prints setting names only, never values. Refuses if a .env is already here.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
for _path in (_ROOT / "src", _ROOT.parent / "P3_Agents" / "src", _ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))

from pm.azure_devops_instance import DEFAULT_CHANNEL, SetupRefused, write_instance


def main(argv: list[str] | None = None, *, folder: Path = _ROOT) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="source", required=True, help="the first P2's .env")
    parser.add_argument("--channel", default=DEFAULT_CHANNEL, help=f"the P1 channel its posts go to (default {DEFAULT_CHANNEL})")
    args = parser.parse_args(argv)
    try:
        names = write_instance(Path(args.source), folder, args.channel)
    except SetupRefused as refused:
        print(f"Nothing was written: {refused}")
        return 1
    print(f"Wrote {folder / '.env'} with {len(names)} settings: {', '.join(names)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
