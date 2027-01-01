"""One agent acts on one request. Several agents can read the same channel (the main one, a project's own, the Azure DevOps copy,
each with its own database), so the claim is a file in the summariser's folder, which they all read from: the first to make it acts."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from pm.adapters.teams import P1_REPO_ROOT

ENV_DIR = "PM_CHAT_CLAIMS_DIR"


def claim(*parts: str) -> bool:
    folder = Path(os.environ.get(ENV_DIR) or P1_REPO_ROOT / "data" / "chat_claims")
    folder.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256("\x1f".join(parts).encode()).hexdigest()
    try:
        os.close(os.open(folder / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return False
    return True
