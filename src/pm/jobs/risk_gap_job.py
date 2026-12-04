"""Gap detection on a schedule: propose a risk-log entry for each blocker that has none and has been blocked longer than the configured threshold, and
propose closing each open entry whose item is no longer blocked.

The same work `scripts/detect_risks.py` does by hand, run once a day for the project:

  - Python finds the gap (a blocked item no risk-log entry covers) and does all the arithmetic; the model only phrases the description, the impact and a mitigation,
    held to the evidence, and a model that is down leaves the template wording;
  - a blocker is covered by an entry that names the item OR cites the exact message the item was created from (pm.risk.gaps.covered_items), so an entry made from a
    channel record is not proposed a second time;
  - a blocker a person already rejected is not proposed again unless its material facts changed; one still awaiting a decision is not piled on;
  - the result is only ever PROPOSALS. Nothing is written to the risk log, and a risk-log proposal is never auto-approved: a person approves or rejects each card;
  - the database's copy of the risk log is first brought level with the file (pm.risklog.runtime), so an edit made there by hand counts;
  - closing is checked first and on its own (pm.risk.closing), reading the log itself, so a failure in one half does not lose the other.

The evaluation state is read now and not stored.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from spine.config.calendar import is_working_day

from pm.adapters.risk_log import RiskLogStore
from pm.adapters.tracker_factory import get_tracker
from pm.mirror.hook import mirrored
from pm.risk.closing import propose_closing
from pm.risk.gaps import find_gaps
from pm.risk.promotion import plan_promotion
from pm.risk.promotion_config import PromotionConfigError, load_promotion_policy
from pm.risk.proposals import detect_and_propose
from pm.risklog.csv_store import CsvRiskLog
from pm.risklog.runtime import follow_the_log
from pm.scheduling.config import ProjectScheduleConfig
from pm.state.snapshot import build_current_snapshot
from pm.storage.db import DEFAULT_DB_PATH

SKIPPED_NON_WORKING_DAY = "skipped_non_working_day"
NOTHING_NEW = "nothing_new"  # every blocker is covered, too young, or already proposed or rejected: a finished run that made nothing
PROPOSED = "proposed"
FAILED = "failed"


@dataclass
class RiskGapResult:
    status: str
    detail: str
    proposals: list[str] = field(default_factory=list)  # ids of the proposals made by THIS run
    items: list[str] = field(default_factory=list)  # the blockers they are for
    closing: list[str] = field(default_factory=list)  # the risk ids this run asked about closing


def _gateway(kind: str, gaps):
    if kind == "scripted":
        from pm.risk.scripted import ScriptedRiskGateway

        return ScriptedRiskGateway(gaps)
    from spine.llm.gateway import LLMGateway

    return LLMGateway()


def _propose_entries(snapshot, gateway_kind: str, db_path) -> RiskGapResult:
    """One proposal per blocker missing from the risk log and old enough."""
    try:
        policy = load_promotion_policy()
    except PromotionConfigError as exc:
        return RiskGapResult(FAILED, f"the promotion configuration is unusable, so nothing was proposed: {exc}")
    try:
        gaps = [c.gap for c in plan_promotion(snapshot, policy, db_path=db_path).eligible] if policy is not None else find_gaps(snapshot)
        if not gaps:
            return RiskGapResult(NOTHING_NEW, "no blocker is missing from the risk log and old enough to propose")
        results = detect_and_propose(snapshot, _gateway(gateway_kind, gaps), db_path=db_path, promotion=policy)
    except Exception as exc:  # noqa: BLE001 - a failed run must not take the scheduler down; it is tried again at the next start
        return RiskGapResult(FAILED, f"gap detection failed: {type(exc).__name__}: {exc}")
    made = [r for r in results if r.created]
    if not made:
        return RiskGapResult(NOTHING_NEW, f"{len(results)} blocker(s) already proposed or rejected earlier: nothing new")
    return RiskGapResult(PROPOSED, f"{len(made)} risk-log proposal(s) waiting for a person", proposals=[r.proposal_id for r in made], items=[r.item_id for r in made])


def _with_closing(result: RiskGapResult, snapshot, risk_log: RiskLogStore | None, db_path) -> RiskGapResult:
    """Add to the entries' result what asking about closing made. Either half failing makes the run a failed one, so it is tried again; both are
    idempotent, so the half that worked is not repeated."""
    try:
        made = propose_closing(snapshot, (risk_log or CsvRiskLog()).list_risks(), get_tracker(db_path=db_path), db_path=db_path)
    except Exception as exc:  # noqa: BLE001 - as above
        return replace(result, status=FAILED, detail=f"{result.detail}; closing could not be checked: {type(exc).__name__}: {exc}")
    if not made:
        return result
    return replace(
        result, status=result.status if result.status == FAILED else PROPOSED,
        detail=f"{result.detail}; {len(made)} closing proposal(s) waiting for a person",
        proposals=[*result.proposals, *(m.proposal_id for m in made)], closing=[m.risk_id for m in made],
    )


@mirrored
def run_risk_gap_job(
    config: ProjectScheduleConfig,
    gateway_kind: str = "llm",
    *,
    moment: datetime | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    risk_log: RiskLogStore | None = None,
) -> RiskGapResult:
    """Idempotent: a second run the same day finds what the first proposed. Never raises into the scheduler."""
    resolved = moment or datetime.now(timezone.utc)
    local_day = resolved.astimezone(ZoneInfo(config.timezone)).date()
    if not is_working_day(local_day, config):
        return RiskGapResult(SKIPPED_NON_WORKING_DAY, f"{local_day} is not a working day for this project")
    follow_the_log(db_path)  # an edit made in the risk log file by hand
    try:
        snapshot = build_current_snapshot(db_path=db_path, taken_at=resolved.isoformat(), tz_name=config.timezone)
    except Exception as exc:  # noqa: BLE001 - a failed run must not take the scheduler down; it is tried again at the next start
        return RiskGapResult(FAILED, f"gap detection failed: {type(exc).__name__}: {exc}")
    return _with_closing(_propose_entries(snapshot, gateway_kind, db_path), snapshot, risk_log, db_path)
