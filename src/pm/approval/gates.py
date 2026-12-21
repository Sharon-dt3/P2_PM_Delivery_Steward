"""Human gates the operator has chosen to remove (decided 20 Dec 2026), each switched on by its own setting and each off unless set.

The rules live here and nowhere else, so what the service does and what is shown about it cannot disagree:

- a weekly status report is saved by the system, only when every channel this run reports to is on the operator's list of test channels
  (PM_AUTO_SAVE_REPORTS_FOR, channel ids, comma-separated). A report that is not tied to any channel is not saved by the system, because
  there is nothing to check. It is only ever saved, never sent;
- a risk-log proposal is recorded by the system (PM_AUTO_RECORD_RISKS=1) with the default severity, and the severity is marked as defaulted, so
  the entries nobody looked at can be told from the rest;
- a tracker batch is written by the system only when it is nothing but comments, and only up to a daily cap
  (PM_AUTO_TRACKER_COMMENTS_PER_DAY, a whole number; 0, nothing or anything else means off). A batch that would create an item, or that would go over
  the cap, is left for a person, whole.

Nothing here posts anything. A first approval for a message is a separate switch (PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN) in pm.approval.service."""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from spine.approval.proposals import Proposal

REPORTS_VARIABLE = "PM_AUTO_SAVE_REPORTS_FOR"
RISKS_VARIABLE = "PM_AUTO_RECORD_RISKS"
COMMENTS_VARIABLE = "PM_AUTO_TRACKER_COMMENTS_PER_DAY"


@dataclass(frozen=True)
class GatePolicy:
    save_reports_for: frozenset[str] = frozenset()  # channel ids; empty means the system never saves a report
    record_risks: bool = False
    tracker_comments_a_day: int = 0  # 0 means the system never writes to the tracker


def load_gate_policy(environment: Mapping[str, str] | None = None) -> GatePolicy:
    held = os.environ if environment is None else environment
    channels = frozenset(part.strip() for part in held.get(REPORTS_VARIABLE, "").split(",") if part.strip())
    try:
        comments = max(0, int(held.get(COMMENTS_VARIABLE, "0").strip() or "0"))
    except ValueError:
        comments = 0  # a setting that cannot be read switches the gate off, never on
    return GatePolicy(channels, held.get(RISKS_VARIABLE, "") == "1", comments)


def report_hold(policy: GatePolicy, channel_ids: Iterable[str]) -> str | None:
    """Why the system does not save this report, or None."""
    if not policy.save_reports_for:
        return "saving reports automatically is off"
    ids = {c for c in channel_ids if c}
    if not ids:
        return "the report is not tied to a channel, so it cannot be checked against the test channels"
    outside = sorted(ids - policy.save_reports_for)
    if outside:
        return f"{len(outside)} channel(s) it reports to are not on the list of test channels"
    return None


def risk_hold(policy: GatePolicy) -> str | None:
    return None if policy.record_risks else "recording risk entries automatically is off"


def comment_count(proposal: Proposal) -> int:
    return sum(1 for item in proposal.payload.get("items", []) if item.get("kind") == "comment")


def tracker_hold(policy: GatePolicy, proposal: Proposal, used_today: int) -> str | None:
    """Why the system does not write this tracker batch, or None. `used_today` is the comments it has already written today."""
    if policy.tracker_comments_a_day <= 0:
        return "writing to the tracker automatically is off"
    items = proposal.payload.get("items", [])
    if not items or any(item.get("kind") != "comment" for item in items):
        return "the batch creates an item or has something that is not a comment; only comments are written automatically"
    wanted = comment_count(proposal)
    if used_today + wanted > policy.tracker_comments_a_day:
        return (
            f"{wanted} comment(s) would take today's total past the cap of {policy.tracker_comments_a_day} "
            f"({used_today} already written)"
        )
    return None
