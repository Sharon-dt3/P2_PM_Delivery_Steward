"""The job body for a channel brief (see pm.channelbrief): what a scheduler fires, and what scripts/run_channel_brief.py runs by hand.

Reads the real record, computes the facts, renders the message, and PROPOSES it (pm.channelbrief.proposal): nothing is sent. From the same
record it also proposes the two batches (tracker changes, risk-log entries: pm.channel.batches), so a scheduled day needs nothing run by hand
(PM_CHANNEL_BATCHES=0 turns that off); reading a record again proposes nothing new. A person
approves, edits or rejects it through pm.approval.service (a Teams card, the dashboard, scripts/approve.py), and only then is it posted,
through the publisher chosen by TEAMS_PUBLISHER_MODE, to a channel on P1's allowlist, logged and audited. With nothing real to report from
(no record, a stale one, one P1 was not cleared to pass on) it proposes nothing and says why: it never falls back to anything else.

Either brief can also carry the tracker's part (`tracker=True`; pm.channelbrief.tracker_section), before the chat's: in the morning where the work stands,
in the evening what changed today. Then either part alone is enough to make a brief, and the one that could not be made is said in the message. An evening
on which nothing changed and the chat has no record proposes nothing. With `batches=False` nothing is proposed from the record: a second P2
reads the same chat as the first, and would otherwise raise the same tracker and risk batches a second time.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from spine.config.calendar import is_working_day

from pm.adapters.risk_log import RiskLogMock
from pm.adapters.tracker_factory import get_tracker
from pm.approval.proposals import NOT_ATTEMPTED
from pm.approval.service import ApprovalPolicy
from pm.channel.batches import TrackerView, consume
from pm.channel.gate import log_refusal
from pm.channel.record import RecordRefused
from pm.channelbrief.commits import repos_for
from pm.channelbrief.facts import (
    MORNING,
    ChannelBriefFacts,
    NoUsableRecord,
    P1Directory,
    compute_channel_brief_facts,
    find_record,
    outcomes_root,
)
from pm.channelbrief.proposal import propose_channel_brief, propose_with_tracker
from pm.channelbrief.render import render_message, render_with_tracker
from pm.channelbrief.tracker_section import (
    NoTrackerBrief,
    TrackerSection,
    tracker_changes_section,
    tracker_name,
    tracker_section,
)
from pm.jobs.proposal_flow import propose_for_approval
from pm.mirror.hook import mirrored
from pm.risklog.runtime import follow_the_log
from pm.scheduling.config import ProjectScheduleConfig
from pm.storage.db import DEFAULT_DB_PATH

PROPOSED_FROM_RECORD = "proposed_from_record"  # a brief was made and proposed (from the record, the tracker or both)
SKIPPED_NON_WORKING_DAY = "skipped_non_working_day"
NO_DATA = "no_data"  # nothing real to make a brief from: nothing is proposed
RECORD_NOT_WRITTEN_YET = "record_not_written_yet"  # why a NO_DATA brief had nothing: P1 has not written the day's record, which may still come
ENV_LABEL = "PM_CHANNEL_BRIEF_LABEL"
ENV_BATCHES = "PM_CHANNEL_BATCHES"  # "0" turns off proposing the tracker and risk batches from the record (default: on)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChannelBriefResult:
    channel_id: str
    channel_name: str
    kind: str
    status: str
    detail: str
    message: str | None = None
    facts: ChannelBriefFacts | None = None
    delivery_status: str = NOT_ATTEMPTED
    delivery_detail: str = ""
    proposal_id: str | None = None
    record_code: str = ""  # RECORD_NOT_WRITTEN_YET while a brief is held for the day's record; "" otherwise
    skip_reason: str = ""  # for NO_DATA with nothing broken, why there was nothing to say; the run is then recorded as skipped, not failed
    batches: str = ""  # what proposing the tracker and risk batches from the same record did: off | error | refused | a sentence


@mirrored
def run_channel_brief_job(
    config: ProjectScheduleConfig,
    channel_name: str,
    kind: str,
    *,
    moment: datetime | None = None,
    db_path: str | Path = DEFAULT_DB_PATH,
    publisher=None,
    policy: ApprovalPolicy | None = None,
    outcomes_dir: Path | None = None,
    directory: P1Directory | None = None,
    dry_run: bool = False,
    tracker: bool = False,
    batches: bool = True,
    hold_for_record: bool = False,
) -> ChannelBriefResult:
    """`config` carries the channel's own timezone and working days (from P1's channel config); `kind` is "morning" or "evening".
    Idempotent: a second run for the same channel, day and kind finds the proposal the first made. `dry_run` makes the message and
    proposes nothing. `hold_for_record` proposes nothing while P1's record for the day is still to come, even when the tracker has news, so
    that the brief can be asked for again once the record is there."""
    resolved_moment = moment or datetime.now(timezone.utc)
    local_day = resolved_moment.astimezone(ZoneInfo(config.timezone)).date()
    base = {"channel_id": config.channel_id, "channel_name": channel_name, "kind": kind}

    if not is_working_day(local_day, config):
        return ChannelBriefResult(**base, status=SKIPPED_NON_WORKING_DAY, detail=f"{local_day} is not a working day for {channel_name}")
    if not dry_run:
        follow_the_log(db_path)  # both parts of the message read the database's copy of the risk log
    facts, record_problem, record_code = None, "", ""
    try:
        facts = compute_channel_brief_facts(
            config.channel_id, channel_name, kind, local_day, db_path=db_path, outcomes_dir=outcomes_dir, directory=directory,
            repos=repos_for(channel_name, config.channel_id), timezone=config.timezone,
        )
    except NoUsableRecord as exc:
        if exc.code not in ("no_record", "record_not_written_yet"):  # a refused record is P1 withholding consent: leave the same row P2's other readers leave
            _log_refused(db_path, config.channel_id, local_day, exc)
        record_problem, record_code = exc.reason, exc.code

    if hold_for_record and record_code == RECORD_NOT_WRITTEN_YET:
        return ChannelBriefResult(**base, status=NO_DATA, detail=f"nothing proposed yet: {record_problem}", record_code=record_code)

    if tracker:
        return _brief_with_tracker(
            config, base, facts, record_problem, moment=resolved_moment, local_date=local_day.isoformat(),
            db_path=db_path, publisher=publisher, policy=policy, dry_run=dry_run, batches=batches, record_code=record_code,
        )
    if facts is None:
        quiet = _quiet_because(local_day.isoformat(), record_code, "")
        return ChannelBriefResult(**base, status=NO_DATA, detail=f"nothing proposed: {record_problem}", skip_reason=quiet)

    label = os.environ.get(ENV_LABEL, "")
    message = render_message(facts, label=label)
    if dry_run:
        return ChannelBriefResult(**base, status=PROPOSED_FROM_RECORD, detail="dry run: nothing proposed", message=message, facts=facts)
    status, detail, proposal_id = propose_for_approval(
        lambda: propose_channel_brief(facts, target_channel=config.publish_channel_id, label=label, db_path=db_path),
        local_date=facts.local_date, db_path=db_path, publisher=publisher, policy=policy,
    )
    return ChannelBriefResult(
        **base, status=PROPOSED_FROM_RECORD, detail=f"built from P1's record for {facts.record_date}", message=message, facts=facts,
        delivery_status=status, delivery_detail=detail, proposal_id=proposal_id,
        batches=_propose_batches(Path(facts.sources["record"]), db_path) if batches else "off",
    )


BATCHES_PROPOSED = "batches_proposed"  # the batches job read the day's record
BATCHES_KIND = "batches"


@mirrored
def run_channel_batches_job(
    config: ProjectScheduleConfig, channel_name: str, *, moment: datetime | None = None, db_path: str | Path = DEFAULT_DB_PATH,
    outcomes_dir: Path | None = None,
) -> ChannelBriefResult:
    """For a second P2 that makes no channel brief of its own (--tracker-only): propose the tracker and risk batches from the day's record, and post nothing.
    Run once a day after P1 has written the record. Reading the same record again proposes nothing new, and a day without a record proposes nothing."""
    local_day = (moment or datetime.now(timezone.utc)).astimezone(ZoneInfo(config.timezone)).date()
    base = {"channel_id": config.channel_id, "channel_name": channel_name, "kind": BATCHES_KIND}
    if not is_working_day(local_day, config):
        return ChannelBriefResult(**base, status=SKIPPED_NON_WORKING_DAY, detail=f"{local_day} is not a working day for {channel_name}")
    found = find_record(config.channel_id, local_day, outcomes_dir or outcomes_root())
    if found is None or found[1] != local_day:
        return ChannelBriefResult(**base, status=NO_DATA, detail=f"nothing proposed: P1 has no record for {channel_name} on {local_day} yet")
    done = _propose_batches(found[0], db_path)
    return ChannelBriefResult(**base, status=BATCHES_PROPOSED, detail=f"read P1's record for {local_day}", batches=done)


def _brief_with_tracker(
    config, base, facts: ChannelBriefFacts | None, record_problem: str, *, moment: datetime, local_date: str,
    db_path, publisher, policy, dry_run: bool, batches: bool, record_code: str = "",
) -> ChannelBriefResult:
    section: TrackerSection | None = None
    tracker_problem = ""
    tracker_broke = False
    kind = base["kind"]
    try:
        if kind == MORNING:
            section = tracker_section(moment, config.timezone, db_path=db_path)
        else:
            section = tracker_changes_section(moment, config.timezone, since=config.morning_brief_time, db_path=db_path)
    except NoTrackerBrief as exc:
        tracker_problem = str(exc)
        tracker_broke = exc.__cause__ is not None  # a cause means it could not be read; none means there was nothing to report
        logger.warning("channel_brief_no_tracker_part reason=%s cause=%s", exc, repr(exc.__cause__))
    except Exception as exc:  # noqa: BLE001 - the chat part must still go out when the tracker part fails in a way nobody foresaw
        tracker_problem = f"{tracker_name()} could not be summarised"
        tracker_broke = True
        logger.warning("channel_brief_tracker_part_failed error=%s: %s", type(exc).__name__, exc)

    if facts is None and (section is None or not section.has_news):
        why = "; ".join(filter(None, (tracker_problem or "nothing changed in the tracker", record_problem)))
        quiet = "" if tracker_broke else _quiet_because(local_date, record_code, tracker_problem or f"nothing new in {tracker_name()}")
        return ChannelBriefResult(**base, status=NO_DATA, detail=f"nothing proposed: {why}", skip_reason=quiet)

    label = os.environ.get(ENV_LABEL, "") or config.message_label
    message = render_with_tracker(
        kind, section.tracker_name if section else tracker_name(), local_date, tracker_content=section.content if section else None,
        tracker_missing=tracker_problem, facts=facts, chat_missing=record_problem, label=label,
    )
    made_from = " and ".join(filter(None, (section and section.tracker_name, facts and f"P1's record for {facts.record_date}")))
    if dry_run:
        return ChannelBriefResult(**base, status=PROPOSED_FROM_RECORD, detail=f"dry run: nothing proposed (from {made_from})", message=message, facts=facts)
    status, detail, proposal_id = propose_for_approval(
        lambda: propose_with_tracker(
            kind, message, section=section, facts=facts, channel_id=config.channel_id, channel_name=base["channel_name"], local_date=local_date,
            target_channel=config.publish_channel_id, db_path=db_path,
        ),
        local_date=local_date, db_path=db_path, publisher=publisher, policy=policy,
    )
    return ChannelBriefResult(
        **base, status=PROPOSED_FROM_RECORD, detail=f"built from {made_from}", message=message, facts=facts, delivery_status=status,
        delivery_detail=detail, proposal_id=proposal_id,
        batches=(_propose_batches(Path(facts.sources["record"]), db_path) if batches else "off") if facts else "",
    )


def _quiet_because(local_date: str, record_code: str, tracker_note: str) -> str:
    """Why an empty brief is only quiet: what is missing is news, not a source that could not be read. "" when something is wrong, such as a record
    P1 refused, which leaves the run a failure."""
    if record_code not in ("", "no_record", "record_not_written_yet"):
        return ""
    no_summary = f"there is no work summary for {local_date}" if record_code else ""
    return "nothing to report: " + "; ".join(filter(None, (no_summary, tracker_note)))


def _propose_batches(record_path: Path, db_path) -> str:
    """The tracker and risk batches from the same record. Never raises: the brief is already proposed and a failure here must not take the job
    down. Reading the same record again proposes nothing new (pm.channel.batches fingerprints every item)."""
    if os.environ.get(ENV_BATCHES, "1") == "0":
        return "off"
    try:
        done = consume(record_path, TrackerView.from_adapters(get_tracker(db_path=db_path), RiskLogMock(db_path=db_path)), db_path=db_path)
    except Exception as exc:  # noqa: BLE001 - the brief is already proposed; a failure here must not take the job down
        logger.warning("channel_batches_failed error=%s: %s", type(exc).__name__, exc)
        return "error"
    if done.refused is not None:
        return "refused"
    parts = []
    for name, batch in (("tracker", done.tracker), ("risk", done.risk)):
        parts.append(f"{name}: {'proposed' if batch.created else 'nothing new'} ({batch.items} item(s))")
    return "; ".join(parts)


def _log_refused(db_path, channel_id: str, day, exc: NoUsableRecord) -> None:
    try:
        log_refusal(db_path, f"{channel_id}/{day}.json", RecordRefused(exc.code, exc.reason), consumer="channel_brief")
    except Exception as err:  # noqa: BLE001 - recording a refusal must never take a job down
        logger.warning("channel_brief_refusal_not_logged error=%s: %s", type(err).__name__, err)
