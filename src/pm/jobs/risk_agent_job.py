"""The risk follow-up agent on a schedule: once a working day, the observe-only pass in pm.risk_agent.agent over the project's risk log.

Nothing here posts or proposes. It writes judgements into the agent's own table (risk_judgements) for a person to read, and is off unless
PM_RISK_AGENT=1. The risk log is first brought level with its file, as the gap detector does, so a hand edit counts.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from spine.config.calendar import is_working_day

from pm.adapters.risk_log import RiskLogStore
from pm.adapters.tracker_factory import get_tracker
from pm.commitments.followup import ENV_LEAD, load_followup_settings
from pm.mirror.hook import mirrored
from pm.risk_agent.agent import enabled, run_risk_agent
from pm.risklog.csv_store import CsvRiskLog
from pm.risklog.runtime import follow_the_log
from pm.scheduling.config import ProjectScheduleConfig
from pm.storage.db import DEFAULT_DB_PATH

logger = logging.getLogger(__name__)

SKIPPED_OFF = "skipped_off"
SKIPPED_NON_WORKING_DAY = "skipped_non_working_day"
JUDGED = "judged"
NOTHING_DUE = "nothing_due"
FAILED = "failed"


def _lead() -> str | None:
    try:
        return load_followup_settings().lead_id
    except Exception:  # noqa: BLE001 - no lead known: the agent then cannot escalate, which is a held-back action, not a failure
        return (os.environ.get(ENV_LEAD) or "").strip() or None


def _gateway(kind: str):
    if kind == "scripted":
        raise ValueError("the risk agent has no scripted gateway: it needs a model, so it is off rather than faked")
    from spine.llm.gateway import LLMGateway

    return LLMGateway()


@mirrored
def run_risk_agent_job(
    config: ProjectScheduleConfig,
    gateway_kind: str = "llm",
    *,
    moment: datetime | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    risk_log: RiskLogStore | None = None,
):
    """Never raises into the scheduler. Returns (status, detail)."""
    if not enabled():
        return SKIPPED_OFF, "PM_RISK_AGENT is not 1"
    resolved = moment or datetime.now(timezone.utc)
    local_day = resolved.astimezone(ZoneInfo(config.timezone)).date()
    if not is_working_day(local_day, config):
        return SKIPPED_NON_WORKING_DAY, f"{local_day} is not a working day for this project"
    try:
        follow_the_log(db_path)
        done = run_risk_agent(
            gateway=_gateway(gateway_kind), risk_log=risk_log or CsvRiskLog(), tracker=get_tracker(db_path=db_path),
            lead_id=_lead(), db_path=db_path, now=resolved,
        )
    except Exception as exc:  # noqa: BLE001 - tried again at the next run
        logger.warning("risk agent job failed: %s: %s", type(exc).__name__, exc)
        return FAILED, f"{type(exc).__name__}: {exc}"
    return (JUDGED, f"{len(done)} risk(s) judged, none acted on") if done else (NOTHING_DUE, "no open risk is due a look")
