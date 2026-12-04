"""The database's copy of the risk log. The CSV is the record; the copy is what the briefs, the weekly report and gap detection read.

It is brought level after a write made by approving (pm.approval) and, so that an edit a person makes in the file by hand is seen, before the jobs
that read it (`follow_the_log`). Replaced from the file, never appended to. Neither function raises: a file that cannot be read leaves the copy as
it was, and says so in the log.
"""

from __future__ import annotations

import logging
from pathlib import Path

from pm.adapters.risk_log import RiskLogStore
from pm.mirror.supabase_mirror import _is_the_configured_database
from pm.risklog.csv_store import CsvRiskLog
from pm.risklog.sync import RiskLogSync

logger = logging.getLogger("pm.risklog")

REFRESHED = "refreshed"
SKIPPED = "skipped"


def refresh_runtime_copy(risk_log: RiskLogStore, db_path: str | Path) -> str:
    """Make the database's copy exactly what `risk_log` holds. Returns "refreshed", or "stale: why"."""
    try:
        RiskLogSync(CsvRiskLog(), None, db_path=db_path)._refresh_runtime(risk_log.list_risks())
    except Exception as exc:  # noqa: BLE001 - the copy is derived: whatever stopped it, the record itself stands
        logger.warning("risk log runtime copy not refreshed: %s: %s", type(exc).__name__, exc)
        return f"stale: {type(exc).__name__}: {exc}"[:200]
    return REFRESHED


def follow_the_log(db_path: str | Path) -> str:
    """Before a job reads the copy: bring it level with the risk log file. Only for the configured database, so a temporary or test database is never
    overwritten with the real log. Returns "refreshed", "skipped", or "stale: why"."""
    if not _is_the_configured_database(db_path):
        return SKIPPED
    return refresh_runtime_copy(CsvRiskLog(), db_path)
