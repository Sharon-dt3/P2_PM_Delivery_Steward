"""The P2 tab: pending morning briefs, edit / approve / reject, retry, audit.

Thin: every button calls pm.approval.service -- the same functions the command
line and the Teams card use -- so the page can do nothing they cannot.
"""

from __future__ import annotations

import streamlit as st
from spine.approval.proposals import APPROVED, ProposalStore

from pm.approval import service
from pm.approval.audit import audit_trail, describe, recent_proposals
from pm.dashboard.names import channel_name
from pm.dashboard.p1_panel import p1_db_path


def _done(level: str, result: service.ActionResult) -> None:
    """Show the outcome once the page has refreshed with the new state."""
    st.session_state["flash"] = (level, f"{result.outcome}: {result.detail}")
    st.rerun()


def render(*, policy: service.ApprovalPolicy, acting_as: str | None, db_path: str) -> None:
    _pending(policy, acting_as, db_path)
    _unsent(policy, acting_as, db_path)
    st.divider()
    _audit(db_path)


def _pending(policy, acting_as, db_path) -> None:
    st.header("Awaiting a decision")
    pending = service.list_pending_approvals(db_path=db_path)
    if not pending:
        st.info("Nothing is awaiting approval.")
    for item in pending:
        if item.type in service.RISK_WRITE_TYPES:
            _pending_risk_entry(item, policy, acting_as, db_path)
            continue
        if item.type in service.RISK_CLOSE_TYPES:
            _pending_risk_close(item, policy, acting_as, db_path)
            continue
        if item.type in service.TRACKER_WRITE_TYPES:
            _pending_tracker_changes(item, policy, acting_as, db_path)
            continue
        if item.type in service.REPORT_WRITE_TYPES:
            _pending_report(item, policy, acting_as, db_path)
            continue
        if item.type not in service.MESSAGE_TYPES:
            _pending_proposal_only(item, policy, acting_as, db_path)
            continue
        with st.container(border=True):
            st.subheader(f"{item.local_date}  →  {channel_name(item.target_channel, p1_db_path())}")
            created = item.created_at.split(".")[0].replace("T", " ") + " UTC"
            st.caption(f"proposal {item.proposal_id[:8]}… · proposed {created} · {item.type}")
            why = service.explain_hold(item.proposal_id, policy=policy, db_path=db_path)
            if why:
                st.caption(f"Waiting for you because: {why}.")
            else:
                st.caption("Nothing is holding this back: auto-approve will take it on its next run.")
            with st.expander("What the agent proposed (the exact text that will be posted)", expanded=True):
                st.text(item.content)
            edited = st.text_area(
                "Edit before approving (optional)", value=item.content, key=f"edit_{item.proposal_id}", height=200
            )
            is_edit = edited.replace("\r\n", "\n").strip() != item.content.replace("\r\n", "\n").strip()
            if is_edit:
                st.caption("You have edited the text: this version will be sent, and the original is kept in the audit trail.")
            reason = st.text_input("Reason, if rejecting (optional)", key=f"reason_{item.proposal_id}")
            approve_col, reject_col = st.columns(2)
            if acting_as:
                if approve_col.button("Approve", key=f"approve_{item.proposal_id}", type="primary"):
                    result = service.approve_and_send(
                        item.proposal_id, approver_id=acting_as, edited_content=edited if is_edit else None,
                        policy=policy, db_path=db_path,
                    )
                    _done("success" if result.outcome == service.SENT else "warning", result)
                if reject_col.button("Reject", key=f"reject_{item.proposal_id}"):
                    result = service.reject(
                        item.proposal_id, approver_id=acting_as, reason=reason or None, policy=policy, db_path=db_path
                    )
                    _done("warning", result)


def _pending_risk_entry(item, policy, acting_as, db_path) -> None:
    """A risk-log proposal (PM-16 gap, PM-19 promotion, or a batch from a channel record): Approve writes it to the risk log, so the
    approver rates the severity first (the agent proposes none). No edit box: a risk entry is approved as proposed or rejected."""
    with st.container(border=True):
        st.subheader(item.summary)
        created = item.created_at.split(".")[0].replace("T", " ") + " UTC"
        st.caption(f"proposal {item.proposal_id[:8]}… · proposed {created} · {item.type}")
        st.caption("Approving writes this to the risk log (risk_log/risks.csv). Auto-approve never takes one: a person decides.")
        with st.expander("What the agent proposed", expanded=True):
            st.text(item.content)
        severity = st.selectbox("Severity (the agent does not rate it)", ["medium", "low", "high"], key=f"severity_{item.proposal_id}")
        reason = st.text_input("Reason, if rejecting (optional)", key=f"reason_{item.proposal_id}")
        approve_col, reject_col = st.columns(2)
        if acting_as:
            if approve_col.button("Approve", key=f"approve_{item.proposal_id}", type="primary"):
                result = service.approve_and_send(item.proposal_id, approver_id=acting_as, severity=severity, policy=policy, db_path=db_path)
                _done("success" if result.outcome == service.APPLIED_OUTCOME else "warning", result)
            if reject_col.button("Reject", key=f"reject_{item.proposal_id}"):
                result = service.reject(item.proposal_id, approver_id=acting_as, reason=reason or None, policy=policy, db_path=db_path)
                _done("warning", result)


def _pending_as_proposed(item, policy, acting_as, db_path, *, explains: str, shown_as: str = "What the agent proposed") -> None:
    """A proposal that carries something out and is approved whole or rejected: what it is, what approving does, no edit box."""
    with st.container(border=True):
        st.subheader(item.summary)
        created = item.created_at.split(".")[0].replace("T", " ") + " UTC"
        st.caption(f"proposal {item.proposal_id[:8]}… · proposed {created} · {item.type}")
        st.caption(explains)
        with st.expander(shown_as, expanded=True):
            st.text(item.content)
        reason = st.text_input("Reason, if rejecting (optional)", key=f"reason_{item.proposal_id}")
        approve_col, reject_col = st.columns(2)
        if acting_as:
            if approve_col.button("Approve", key=f"approve_{item.proposal_id}", type="primary"):
                result = service.approve_and_send(item.proposal_id, approver_id=acting_as, policy=policy, db_path=db_path)
                _done("success" if result.outcome == service.APPLIED_OUTCOME else "warning", result)
            if reject_col.button("Reject", key=f"reject_{item.proposal_id}"):
                result = service.reject(item.proposal_id, approver_id=acting_as, reason=reason or None, policy=policy, db_path=db_path)
                _done("warning", result)


def _pending_risk_close(item, policy, acting_as, db_path) -> None:
    """Closing a risk-log entry whose item is no longer blocked: Approve marks it closed. The item is checked again at that moment."""
    _pending_as_proposed(
        item, policy, acting_as, db_path,
        explains="Approving marks this entry closed in the risk log; rejecting keeps it open. Nothing is written to the tracker. "
                 "Auto-approve never takes one: a person decides.",
    )


def _pending_tracker_changes(item, policy, acting_as, db_path) -> None:
    """A batch of tracker changes from a channel record (PM-26): Approve creates the items and adds the comments in the tracker. It is
    approved whole or rejected: no edit box. Each item shows the channel message it came from and its whole line."""
    _pending_as_proposed(
        item, policy, acting_as, db_path,
        explains="Approving writes these to the tracker: new items are blocked with nobody assigned, everything written is tagged as "
                 "created by the agent from that channel message, and items already there are skipped. Auto-approve never takes one.",
    )


def _pending_report(item, policy, acting_as, db_path) -> None:
    """A weekly status report: Approve saves it as the final version (the agent never sends it: you do). Approved as proposed or rejected: no
    edit box, because a figure changed by hand would no longer recompute from the snapshots."""
    _pending_as_proposed(
        item, policy, acting_as, db_path, shown_as="The report",
        explains="Approving saves this report as the final version, exactly as shown. Nothing is sent: you send it yourself. Auto-approve never takes one.",
    )


def _pending_proposal_only(item, policy, acting_as, db_path) -> None:
    """A proposal this service can show and reject but not carry out (a type nothing applies yet): no Approve and no edit box."""
    with st.container(border=True):
        st.subheader(item.summary)
        created = item.created_at.split(".")[0].replace("T", " ") + " UTC"
        st.caption(f"proposal {item.proposal_id[:8]}… · proposed {created} · {item.type}")
        st.caption(
            "Nothing applies an approved proposal of this kind yet, so there is no Approve here: you can read it and reject it."
        )
        with st.expander("What the agent proposed", expanded=True):
            st.text(item.content)
        reason = st.text_input("Reason, if rejecting (optional)", key=f"reason_{item.proposal_id}")
        if acting_as and st.button("Reject", key=f"reject_{item.proposal_id}"):
            result = service.reject(
                item.proposal_id, approver_id=acting_as, reason=reason or None, policy=policy, db_path=db_path
            )
            _done("warning", result)


def _unsent(policy, acting_as, db_path) -> None:
    unsent = ProposalStore(db_path).list_by_status(APPROVED)
    if not unsent:
        return
    st.header("Approved, not carried out")
    st.caption("These were approved but the send, or the write to the risk log or the tracker, failed. Retrying does it once.")
    for proposal in unsent:
        with st.container(border=True):
            where = ("the risk log" if proposal.type in service.RISK_WRITE_TYPES | service.RISK_CLOSE_TYPES else "the tracker" if proposal.type in service.TRACKER_WRITE_TYPES
                     else "a saved report file" if proposal.type in service.REPORT_WRITE_TYPES
                     else channel_name(proposal.payload.get("target_channel", "?"), p1_db_path()))
            st.write(f"{proposal.payload.get('local_date', '?')} → {where} · approved by {proposal.approver_id}")
            if acting_as and st.button("Retry", key=f"retry_{proposal.id}"):
                result = service.send_approved(proposal.id, policy=policy, db_path=db_path)
                _done("success" if result.outcome in (service.SENT, service.APPLIED_OUTCOME) else "warning", result)


def _audit(db_path) -> None:
    st.header("Audit trail")
    recent = recent_proposals(limit=20, db_path=db_path)
    if not recent:
        st.info("No proposals yet.")
        return
    labels = {
        r.proposal_id: f"{r.local_date} · {r.status} · {r.approver_id or 'undecided'} · {r.proposal_id[:8]}"
        for r in recent
    }
    picked = st.selectbox("Proposal", [r.proposal_id for r in recent], format_func=labels.get, key="audit_pick")
    trail = audit_trail(picked, db_path=db_path)
    st.text(describe(trail))
    st.subheader("Everything recorded")
    for event in trail.events:
        extra = ", ".join(f"{k}={v}" for k, v in event["details"].items() if v not in (None, "", False))
        st.markdown(f"- `{event['created_at']}` · **{event['actor']}** · {event['action']}" + (f" ({extra})" if extra else ""))
    for attempt in trail.send_attempts:
        st.markdown(f"- send attempt `{attempt['created_at']}` · {attempt['status']} → {attempt['target']}")
