"""A channel brief as a proposal: the same approval gate as every other message.

It is a morning brief or an end-of-day summary like any other (the same proposal types, the same card, the same approval, audit and post),
for a real channel, so everything downstream of here is code that already existed and is already tested. One proposal per channel per
local day per kind; the payload says it came from a channel record and which one, so it can always be traced back.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from spine.approval.proposals import Proposal, ProposalStore

from pm.adapters.item_links import link_items
from pm.adapters.tracker_factory import get_tracker
from pm.approval.audit import AGENT, write_audit
from pm.approval.proposals import BRIEF_PROPOSAL_TYPE, EOD_PROPOSAL_TYPE
from pm.approval.supersede import supersede_older
from pm.channelbrief.facts import MORNING, ChannelBriefFacts
from pm.channelbrief.identity import identify
from pm.channelbrief.render import commit_evidence, evidence_lines, render_message
from pm.channelbrief.tracker_section import TrackerSection
from pm.storage.db import DEFAULT_DB_PATH


def _store_once(proposal_type: str, target: str, local_date: str, *, db_path, build) -> tuple[Proposal, bool]:
    """One proposal per channel per local day per type. `build()` is called only when there is none yet and returns (payload, original model
    output, source references, audit details)."""
    key = f"{proposal_type}:{target}:{local_date}"
    store = ProposalStore(db_path)
    existing = store.get_by_idempotency_key(key)
    if existing is not None:
        return existing, False

    payload, original, source_refs, audit = build()
    proposal = store.create(type=proposal_type, payload=payload, original_model_output=original, source_refs=source_refs, idempotency_key=key)
    write_audit(
        db_path, actor=AGENT, action="proposal.created", proposal_id=proposal.id,
        details={"type": proposal_type, "target": target, "local_date": local_date, **audit},
    )
    supersede_older(proposal, db_path=db_path)  # an older one still waiting for this channel is out of date
    return proposal, True


def _references(lines: list[dict]) -> list[str]:
    return sorted({line["reference_id"] for line in lines if line["reference_id"]})


def _payload(channel_id: str, channel_name: str, target: str, local_date: str, content: str, source: str) -> dict:
    return {
        "channel_id": channel_id,
        "target_channel": target,
        "channel_display_name": channel_name,
        "local_date": local_date,
        "snapshot_taken_at": datetime.now(timezone.utc).isoformat(),
        "source": source,
        "content": content,
    }


def propose_channel_brief(
    facts: ChannelBriefFacts, *, target_channel: str | None = None, label: str = "", db_path: str | Path = DEFAULT_DB_PATH,
) -> tuple[Proposal, bool]:
    """Returns (proposal, created); `created` is False when this channel already has one for this day and kind (in any status)."""
    proposal_type = BRIEF_PROPOSAL_TYPE if facts.kind == MORNING else EOD_PROPOSAL_TYPE
    target = target_channel or facts.channel_id

    def build():
        content = identify(link_items(render_message(facts, label=label), get_tracker(db_path=db_path)), target)
        lines = evidence_lines(facts)
        payload = {**_payload(facts.channel_id, facts.channel_name, target, facts.local_date, content, "channel_record"), "record_date": facts.record_date}
        audit = {"source": "channel_record", "record_date": facts.record_date, "sources": facts.sources}
        return payload, {"content": content, "lines": lines, "dropped": {}}, _references(lines), audit

    return _store_once(proposal_type, target, facts.local_date, db_path=db_path, build=build)


def propose_with_tracker(
    kind: str, message: str, *, section: TrackerSection | None, facts: ChannelBriefFacts | None, channel_id: str, channel_name: str, local_date: str,
    target_channel: str | None = None, db_path: str | Path = DEFAULT_DB_PATH, commits: tuple = (),
) -> tuple[Proposal, bool]:
    """A morning brief or end-of-day summary made with the tracker: its tracker part, the chat part when there is one, as one message. Both are written by code from recorded
    facts, so nothing in it can have been dropped as ungrounded."""
    target = target_channel or channel_id
    source = "+".join(name for name, part in (("tracker", section), ("channel_record", facts)) if part is not None) or "nothing_to_report"

    def build():
        content = identify(link_items(message, get_tracker(db_path=db_path)), target)
        lines = (section.lines if section else []) + (evidence_lines(facts) if facts else commit_evidence(commits))
        payload = _payload(channel_id, channel_name, target, local_date, content, source)
        audit: dict = {"source": source}
        if facts is not None:
            payload["record_date"] = facts.record_date
            audit.update(record_date=facts.record_date, sources=facts.sources)
        if section is not None:
            audit.update(tracker=section.tracker_name, items=len(section.item_ids))
        return payload, {"content": content, "lines": lines, "dropped": {}}, _references(lines), audit

    proposal_type = BRIEF_PROPOSAL_TYPE if kind == MORNING else EOD_PROPOSAL_TYPE
    return _store_once(proposal_type, target, local_date, db_path=db_path, build=build)
