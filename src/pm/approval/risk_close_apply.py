"""Applying an approved closing proposal (pm.risk.closing): which entry becomes `closed`, decided in code.

Checked BEFORE approving and again before writing, against the log and the tracker as they are then: the entry must still be there, still open and
still about that item, and the item must not have become blocked again. Only its status changes. Nothing is sent and the tracker is not written to.
"""

from __future__ import annotations

from dataclasses import dataclass

from spine.approval.proposals import Proposal

from pm.adapters.risk_log import Risk, RiskLogStore, RiskNotFoundError
from pm.adapters.tracker import ItemNotFoundError, Tracker
from pm.risk.closing import RISK_CLOSE_PROPOSAL_TYPE
from pm.risklog.csv_store import RiskLogDataError

RISK_CLOSE_TYPES = frozenset({RISK_CLOSE_PROPOSAL_TYPE})
CLOSED = "closed"


class RiskCloseRefused(ValueError):
    """The entry cannot be closed as things stand; the message says why in words."""


@dataclass(frozen=True)
class RiskClose:
    entry: Risk  # as it will be written


def plan_manual_close(risk_id: str, *, risk_log: RiskLogStore) -> Risk:
    """The entry as written when a person closes it themselves, whatever its ticket's state: it must be there and still open."""
    try:
        entry = risk_log.get_risk(risk_id)
    except RiskNotFoundError:
        raise RiskCloseRefused(f"{risk_id} is not in the risk log") from None
    except RiskLogDataError as exc:
        raise RiskCloseRefused(f"the risk log cannot be read: {exc}") from exc
    if entry.status != "open":
        raise RiskCloseRefused(f"{risk_id} is already {entry.status}")
    return entry.model_copy(update={"status": CLOSED})


def plan_close(proposal: Proposal, *, risk_log: RiskLogStore, tracker: Tracker) -> RiskClose:
    """What approving this proposal writes, without writing it. Raises RiskCloseRefused when it should not be written."""
    if proposal.type not in RISK_CLOSE_TYPES:
        raise RiskCloseRefused(f"{proposal.type} is not a risk-closing proposal")
    risk_id, item_id = proposal.payload["risk_id"], proposal.payload["item_id"]
    try:
        entry = risk_log.get_risk(risk_id)
    except RiskNotFoundError:
        raise RiskCloseRefused(f"{risk_id} is no longer in the risk log; reject this proposal") from None
    except RiskLogDataError as exc:
        raise RiskCloseRefused(f"the risk log cannot be read: {exc}") from exc
    if entry.related_item_id != item_id:
        raise RiskCloseRefused(f"{risk_id} is no longer about {item_id}; reject this proposal")
    if entry.status != "open":
        raise RiskCloseRefused(f"{risk_id} is already {entry.status}; reject this proposal")
    try:
        item = tracker.get_item(item_id)
    except ItemNotFoundError:
        raise RiskCloseRefused(f"{item_id} is not in the tracker, so it cannot be checked; reject this proposal or change the risk log itself") from None
    except Exception as exc:
        raise RiskCloseRefused(f"the tracker could not be read, so {item_id} was not checked; try again") from exc
    if item.status == "blocked":
        raise RiskCloseRefused(f"{item_id} is blocked again, so {risk_id} stays open")
    return RiskClose(entry.model_copy(update={"status": CLOSED}))
