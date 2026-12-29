# Gap detection, scheduled live

Once a day, propose a risk-log entry for each blocker that has none and has been blocked longer than the configured threshold. Opt-in. Only ever PROPOSALS.

| | |
|---|---|
| Turn it on | `--risk-gaps` on `scripts/run_scheduler.py`, or `PM_RISK_GAPS=1`. It needs `--channel-briefs`: it runs on the first channel's calendar. `--risk-gaps-gateway scripted` writes the prose from the facts with no model (default `llm`). |
| When | Ten minutes after the first channel's morning brief, in that channel's timezone, on its working days (08:10 Colombo for p1-agent-test). One job for the whole project: the tracker and the risk log are project-wide, so running it per channel would repeat the same check. |
| What it makes | One approval card per blocker: the blocker, the evidence, how long it has been open against the threshold, a drafted mitigation, an owner only where the tracker names one. Nothing is written to the risk log until a person approves, and a risk-log proposal is **never** auto-approved. |
| A quiet day | Nothing new makes nothing: no card, no model call. |
| Threshold | `config/risk_promotion.yaml` (2 days), or `PM_RISK_PROMOTION_THRESHOLD_DAYS`. A blocker is proposed once it is OLDER than the threshold. |
| Memory | A blocker a person rejected is not proposed again unless its material facts changed. One still awaiting a decision is not piled on. |
| Catch-up | A missed run is made up at the next scheduler start; it only proposes, so a late run needs no hold. |

## Closing an entry whose item is no longer blocked

The same daily job asks about closing, before it looks for gaps. One proposal per **open** entry whose item has left `blocked` since the entry was opened and is
not blocked now. It is written by code (no model), shows the date the item left `blocked` and its status now, and takes **Approve** (the entry becomes
`closed`; it stays in the log and leaves the briefs and the weekly report) or **Reject** (it stays open). No severity, no edit box, never auto-approved,
nothing written to the tracker.

- **Not asked about:** an entry with no item; one whose item has not left `blocked` since the entry was opened (a risk about something else); an item that is
  gone from the tracker or whose status P2 does not recognise.
- **Checked again at approval:** refused, and left waiting, if the item is blocked again, the entry is no longer open, or the tracker cannot be read.
- **Memory:** asked once each time the item leaves `blocked`. A rejected question comes back only if the item is blocked and unblocked again.
- **Blocked again later:** an entry that is no longer open, and was about a block that has since ended, does not cover the new block, so a new entry is
  proposed (and says which earlier entry there was). An entry closed while its block goes on still covers it. This uses the age threshold's own plan, so
  it applies where a threshold is configured, as it is live.
- It reads the risk log itself, so an entry already closed there by hand is not asked about.

## Closing an entry yourself

`scripts/approve.py close-risk RISK_ID --as WHO [--reason TEXT]` (with `--instance FOLDER` for a project's own agent) closes an open entry, whether or
not its item was ever blocked, and also one with no item. WHO must be in `PM_APPROVER_IDS`. Only the log is written, and the audit records who and why.
DEB's **What changed** page runs this command from its **Close** button.

The next morning brief lists it under **Closed since the last brief**, once, also while no sprint is running. This command and an approved closing
proposal are read from the audit, so the entry is listed even if the last brief did not show it. A hand edit of the log leaves no record there, so it
is listed only when the entry was under **Open risks** in the channel's last brief.

## Editing the risk log by hand

The CSV is the record; the briefs, the weekly report and this job read the database's copy of it. The copy follows a write made by approving, and is
brought level with the file before each channel brief, weekly report and gap-detection run, so a hand edit is in the next one. Only the configured
database is refreshed. A file with a mistake in it (a status other than `open`, `mitigated` or `closed`, a date not like 2026-09-20, a changed column)
changes nothing: the copy stays as it was, the scheduler's log says what is wrong, and the gap-detection run is recorded as failed until it is mended.

## What counts as already covered

A blocker is covered by a risk-log entry, in any status (except as just described for a blocker that came back), that

1. **names the item** (`related_item_id`), or
2. **cites the exact message the item was created from.** Entries made from a channel record carry no item link, but they say which message they came from
   ("(From teams-agent-test message 1791364185931 on 2026-10-07.)"), and so does the item (`source_message_id`).

It is a match on one identifier, never on similar wording: a risk that merely reads like a blocker covers nothing. A longer id that merely starts with another is a
different id, and an id with no "message" before it is not a citation.

Before this rule the detector could not see the entries made from chat, so it listed three blockers as gaps that were already in the risk log and would have proposed
near-duplicates every morning. On the live data the blockers it counts as covered went from 3 to 7.

## Still not covered

- A risk entered by hand that describes a blocker in its own words and cites no message and names no item is not recognised as covering it. Link it to the item.
- Gap detection is project-wide. It does not say which channel a gap came from.
