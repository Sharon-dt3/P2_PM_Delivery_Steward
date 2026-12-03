"""Take the seeded sample project, and everything else that did not come from the real tracker, out of a P2 that reads Jira or Azure DevOps.

P2 was first built and tested on a seeded sample project, and a database that began that way still holds it: sample items, people, sprints, commits,
promises and risks, plus risk-log entries raised from test chat. With a real tracker none of it belongs.

  removed    every row of the sample tracker's tables; stored snapshots that hold sample items; sample commits, promises and chat messages inside the
             other stored snapshots; risk-log entries that name no ticket of the real tracker; waiting proposals that came from chat or are weekly drafts
  kept       risk-log entries about a real ticket (their ids unchanged); waiting risk proposals about a real ticket; the audit trail, every decided
             proposal, the record of what was sent and the scheduler's own records
  backed up  the database and the risk log, before anything changes

The real tracker's risks are written to a NEW risk log file; the old file is left exactly as it was.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from spine.approval.proposals import PENDING, ProposalStore
from spine.storage.db import get_connection

from pm.adapters.risk_log import Risk
from pm.adapters.tracker_factory import get_tracker, tracker_kind
from pm.approval import service
from pm.approval.proposals import WEEKLY_REPORT_PROPOSAL_TYPE
from pm.approval.risk_apply import refresh_runtime_copy
from pm.channel.batches import CHANNEL_RISK_PROPOSAL_TYPE, CHANNEL_TRACKER_PROPOSAL_TYPE
from pm.risk.proposals import RISK_PROPOSAL_TYPE
from pm.risklog.csv_store import COLUMNS, CsvRiskLog

# children before parents, so every foreign key still holds while the rows go
SAMPLE_TABLES = (
    "commitment_events", "nudges", "commitments", "item_comments", "item_transitions", "commits", "risks", "items", "sprints", "assignees", "risk_log",
)
NOT_FROM_THE_TRACKER = frozenset({CHANNEL_TRACKER_PROPOSAL_TYPE, CHANNEL_RISK_PROPOSAL_TYPE, WEEKLY_REPORT_PROPOSAL_TYPE})
REASON = "removed with the sample data: it did not come from the tracker"


class CleanupRefused(Exception):
    """Nothing was changed, with the reason in words."""


@dataclass
class Plan:
    kept_risks: list[Risk]
    removed_risks: list[Risk]
    rows: dict[str, int]  # table -> rows to delete
    drop_snapshots: list[str] = field(default_factory=list)
    strip_snapshots: dict[str, str] = field(default_factory=dict)  # taken_at -> the payload without the sample parts
    reject: list[tuple[str, str, str]] = field(default_factory=list)  # (proposal id, type, what it is about)


def _tables(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _without_sample_parts(payload: str) -> str | None:
    """The snapshot with no commits, promises or chat messages, or None when it already has none."""
    data = json.loads(payload)
    channel = data.get("channel") or {}
    if not (data.get("commits") or data.get("commitments") or channel.get("messages")):
        return None
    return json.dumps({**data, "commits": [], "commitments": [], "channel": {**channel, "messages": []}})


def make_plan(db_path: str | Path, risk_log_path: str | Path) -> Plan:
    """What would be removed and kept. Reads only. Refuses with the sample tracker (there the sample project is the project) and when the tracker gives no
    tickets (every risk would look unreal)."""
    if tracker_kind() == "mock":
        raise CleanupRefused("PM_TRACKER is not jira or azure_devops: with the sample tracker the sample data is the project itself")
    tickets = {item.id for item in get_tracker(db_path=db_path).list_items()}
    if not tickets:
        raise CleanupRefused("the tracker returned no tickets, so nothing can be told apart; try again when it can be read")

    conn = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True)
    try:
        present = _tables(conn)
        sample_items = {row[0] for row in conn.execute("SELECT id FROM items")} if "items" in present else set()
        rows = {name: conn.execute(f"SELECT count(*) FROM {name}").fetchone()[0] for name in SAMPLE_TABLES if name in present}
        snapshots = list(conn.execute("SELECT taken_at, payload FROM snapshots")) if "snapshots" in present else []
    finally:
        conn.close()

    real = tickets - sample_items
    risks = CsvRiskLog(risk_log_path).list_risks()
    plan = Plan(
        kept_risks=[r for r in risks if r.related_item_id in real], removed_risks=[r for r in risks if r.related_item_id not in real],
        rows={name: count for name, count in rows.items() if count},
    )
    for taken_at, payload in snapshots:
        if any(item.get("id") in sample_items for item in json.loads(payload).get("items", [])):
            plan.drop_snapshots.append(taken_at)
        elif (stripped := _without_sample_parts(payload)) is not None:
            plan.strip_snapshots[taken_at] = stripped
    for proposal in ProposalStore(db_path).list_by_status(PENDING):
        item = proposal.payload.get("item_id")
        if proposal.type in NOT_FROM_THE_TRACKER or (proposal.type == RISK_PROPOSAL_TYPE and item not in real):
            plan.reject.append((proposal.id, proposal.type, item or str(proposal.payload.get("local_date") or "from chat")))
    return plan


def back_up(db_path: str | Path, risk_log_path: str | Path, folder: Path) -> Path:
    """A complete copy of the database (as SQLite makes one, safe while P2 runs) and of the risk log, in a new folder."""
    target = folder / f"sample-data-{datetime.now(timezone.utc):%Y%m%d-%H%M%S}Z"
    target.mkdir(parents=True, exist_ok=False)
    source, copy = sqlite3.connect(f"file:{Path(db_path).resolve()}?mode=ro", uri=True), sqlite3.connect(target / "pm.db")
    try:
        source.backup(copy)
    finally:
        copy.close()
        source.close()
    shutil.copy2(risk_log_path, target / "risks.csv")
    return target


def apply(plan: Plan, *, db_path: str | Path, risk_log_path: str | Path, new_risk_log: Path, backup_folder: Path, approver: str) -> Path:
    """Do what the plan says. Returns the backup's folder. Refuses, changing nothing, when the new risk log is already there or the approver is not one."""
    if new_risk_log.exists():
        raise CleanupRefused(f"{new_risk_log} already exists; it is left as it is")
    policy = service.load_approval_policy()
    if plan.reject and approver not in policy.approver_ids:
        raise CleanupRefused(f"{approver!r} is not one of the approvers, and waiting proposals have to be rejected by one")
    saved = back_up(db_path, risk_log_path, backup_folder)

    new_risk_log.parent.mkdir(parents=True, exist_ok=True)
    new_risk_log.write_text(",".join(COLUMNS) + "\n", encoding="utf-8")
    log = CsvRiskLog(new_risk_log)
    log.replace_all(plan.kept_risks)

    conn = get_connection(db_path)
    try:
        for name in SAMPLE_TABLES:
            if name in plan.rows:
                conn.execute(f"DELETE FROM {name}")
        conn.executemany("DELETE FROM snapshots WHERE taken_at = ?", [(taken_at,) for taken_at in plan.drop_snapshots])
        conn.executemany("UPDATE snapshots SET payload = ? WHERE taken_at = ?", [(payload, taken_at) for taken_at, payload in plan.strip_snapshots.items()])
        conn.commit()
    finally:
        conn.close()
    outcome = refresh_runtime_copy(log, db_path)
    if outcome != "refreshed":
        raise CleanupRefused(f"the sample data is removed but the database's copy of the risk log was not refreshed ({outcome}); the backup is in {saved}")
    for proposal_id, _type, _about in plan.reject:
        service.reject(proposal_id, approver_id=approver, reason=REASON, policy=policy, db_path=db_path)
    return saved
