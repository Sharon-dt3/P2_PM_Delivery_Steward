#!/usr/bin/env python3
"""Post one labelled test line to a Teams channel, as a PM instance would.

  uv run python scripts/pm_test_message.py --instance instances/pm-jira-abc --channel=19:...@thread.tacv2

DEB runs this from its New agents page before an agent goes live in a channel. It posts through the publisher the reports use, so DEB's kill switch
holds it, and prints one JSON line: {"ok": true|false, "said": "..."}. It never prints the flow's address.
"""

from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
for _path in (_REPO_ROOT / "src", _REPO_ROOT.parent / "P3_Agents" / "src", _REPO_ROOT / "packages" / "spine" / "src"):
    sys.path.insert(0, str(_path))

from pm.channel_check import main

if __name__ == "__main__":
    raise SystemExit(main())
