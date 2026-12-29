# The channel brief

A morning brief and an end-of-day summary for a **real** Teams channel, made only from real Teams data. Nothing in it is generated and nothing
in it comes from the seeded sample project.

## Where every line comes from

| Source | What it gives | How it is read |
|---|---|---|
| **P1's outcome record** (`outcomes/<channel>/<date>.json`) | the day's grounded blockers, decisions, updates and open questions, each with the Teams message it came from, and who on the roster had no say | through the published contract (`pm.channel.record`): the consent flag must be exactly `true` and the schema must match, or nothing is taken |
| **P1's message store** (`P1_DB_PATH`, default `data/p1_live.db`) | who posted each message and when (the record names no author) | read-only; if it is missing no author is shown, and one is never guessed |
| **What this agent did with those messages** | tracker items (`source_message_id`) and risk entries whose text cites a message of the record | found by the real message ids; the sample project's items never match |

Every line is one of P1's grounded lines exactly as P1 verified it, with its author and a `[source](...)` link to the exact Teams message (P1's
stored permalink, the same form as P1's daily digest; with no link stored the line shows the message id, never an invented link), or a fact computed in code (a promise's due
date, an item made from a message, who had no say). The same facts always make the same message. A section with nothing in it says
"none recorded"; a long one is cut at 5 lines and says how many more there are.

## The tracker's part of the morning brief

Opt-in: `PM_MORNING_FROM_TRACKER=1`, or `--tracker-morning` on `scripts/run_scheduler.py`. The morning brief then opens with **From Jira** (or **From Azure
DevOps**), followed by **From the team chat**. The evening summary is unchanged.

| | |
|---|---|
| What | the sprint's progress; what each person has blocked, delivered and pending; open items nobody owns; open risks on those items. From the tracker `PM_TRACKER` names |
| Which items | those of the sprint(s) running that day, plus anything blocked in the same projects. `PM_MORNING_BRIEF_PROJECTS` narrows it |
| Not read | commits, chat messages, promises: P2's own database holds the seeded sample ones. A risk is shown only when it is about an item shown |
| Wording | by code, no model, in the chat brief's style: counted sections (Blocked, Delivered, Pending, Nobody owns these, Open risks), one ticket per line with who holds it, "none recorded" when empty; a section longer than 30 is cut and says how many more |
| A part that cannot be made | the message says so in one line and still carries the other part. No error text is ever posted. With neither, nothing is proposed |
| Approval | the same proposal type and rule as any morning brief: **on a channel where a person has already approved a message, it is auto-approved** |

A second P2 (`--tracker-only`) makes the same two-part morning brief from its own tracker. It proposes no tracker or risk batches from the record: the first P2 does that.

## The tracker's part of the end-of-day summary

Opt-in: `PM_EVENING_FROM_TRACKER=1`, or `--tracker-evening`. The summary opens with **From Jira** (or **From Azure DevOps**): what changed since the channel's
morning, in the running sprint, as counted sections (Shipped, Newly blocked, Moved still open, Other changes), written by code. The chat's part follows.

| | |
|---|---|
| Comparison | every ticket as the channel's last summary saw it (kept in `data/evening_seen/`), against every ticket now, so a removed, new or handed-over ticket and a change made overnight are listed. The first summary, with nothing kept yet, compares with the morning rebuilt from the tracker's history, which cannot show those |
| Replaces | the separate tracker-changes post: with the switch on it is not scheduled, so there is one evening message. **No model words the changes** |
| A quiet day | still posted when the chat has a record (the sections say "none recorded"); with no change and no record, nothing is proposed |
| Approval | the end-of-day rule: auto-approved on a channel where a person has approved a message |

## Which record

* **Morning** (08:00 in the channel's own timezone): the newest record **before today**, i.e. what the team said on the last working day. If that
  record is more than a day old the brief says how old it is.
* **Evening** (P1's daily digest time + 15 minutes): **today's** record. P1 writes it after its digest, so the evening summary waits for it and
  never reads an old one in its place.
* Nothing real (no record in the last 7 days, a record P1 was not cleared to pass on, a file that is not the contract) means **nothing is
  proposed** and the reason is said. A refused record leaves a `record.refused` row, like P2's other readers.

## Sections

Blockers, Decisions, Updates, Open questions (always shown); **Said they would** (promises, read with the existing commitment rules, "tomorrow" resolved
against the day it was *said*, each marked past due / due today / coming up and never "done", because nothing here can see whether it was);
**Turned into work** (items and risk entries made from these messages, e.g. `PM-031 (blocked)`, `RISK-004 (high)`); **No say that day**
(roster members the record lists as having posted nothing).

## The approval gate

A channel brief is a proposal like any other (the same morning-brief and end-of-day-summary types, so the same Teams card, dashboard, audit and
post): one per channel per day per kind, **nothing sent until a person approves it**, posted only to a channel on P1's allowlist. The payload
says it came from a channel record and which one, and the proposal keeps every line with the message behind it.

## One message, one bullet

P1 can record one message as several lines (it splits a long message into the points it makes). A reader should not see one person's one message as
three separate blockers, so lines with the same source message are shown as **one bullet** within their section: every sentence exactly as P1
recorded it, in its order, joined with a space, followed by who said it and one source link. Bullets are in the order their messages first appear.
The heading and the `PM_CHANNEL_BRIEF_LINES` limit count bullets (messages), not sentences. The proposal's evidence still keeps every line
separately, so nothing about what P1 recorded is merged away. The tracker and risk batches already worked this way (one item per message).

## Who owns what: "Nobody owns these yet"

Everything the agent creates from a channel message is blocked and has nobody assigned, so without a call-out those items sit in the tracker
unseen. The brief ends with a standing list: this channel's tracker items that have **no assignee and are not done**, whatever day they were
created, one line each (`PM-031 (blocked): <title> (from message <id>)`), cut to `PM_CHANNEL_BRIEF_LINES` with a count of the rest. Assign an item in
the tracker and it drops off the next brief.

An item is "this channel's" only when P1's message store says its source message was posted in this channel. Items from another channel, the
seeded sample project (PM-018 and the rest) and anything P1 never saw are never listed, and with P1's store unreadable the section is left out
rather than guessed. The sample-project morning brief has the same idea as a section, "Nobody is assigned", worded by code and never by the model.

## The project's commits (opt-in)

With `PM_CHANNEL_REPOS` set for a channel, its brief also shows the commits made on the day it reports (the previous calendar day in the morning,
the same day in the evening, in the channel's own timezone), read from the listed git repositories, read-only:

```
PM_CHANNEL_REPOS="p1-agent-test=/path/to/P2_PM_Delivery_Steward,/path/to/P3_Agents"
```

A repository may instead be written `github:Owner/name`. It is then fetched from GitHub first, as commit history only (no file contents), into
`data/commit_history/`, with the machine's own git sign-in; one that cannot be fetched is read as last fetched and the audit says `stale`.
`PM_COMMIT_AUTHORS="Member Name=git name|another git name;..."` lists only those people's commits, each under the member's name.

Channels split by `;`, a channel's repositories by `,`, the channel by display name or id. A channel with none configured has no commit sections.
One section, **Commits on <date>**: each author's commits under their name (20 each, the rest counted), from any branch of those repositories. Every
line has the short hash, the subject, the repository, whether it names a tracker item (see `docs/commit_convention.md`), and a `[source]` link to the
commit on GitHub. The link goes to the `dt3org` remote when it holds the commit, else `origin`; a commit that is not pushed has no link. A repository
that cannot be read leaves the section out and the audit says `unreadable`; the brief is still made. Subjects are shown as written (a Markdown link in
one is defused), so anything in a commit subject is visible to the channel.

## Automatic end to end

Nothing in a normal day is run by hand:

1. **The scheduler** (`run_scheduler.py --channel-briefs ...`) makes each channel's morning and evening brief at its own time, and from the
   same record also proposes the **tracker** and **risk-log** batches (`PM_CHANNEL_BATCHES=0` turns that off; reading a record again proposes nothing new).
2. **A Power Automate flow on a 5-minute timer** calls the API's `ClaimNewApprovals` action (`/claim_new_approvals`). It returns only the pending
   proposals no card has been sent for, and records each as handed out in the same transaction (`pm.approval.card_delivery`), so a card is posted
   **once**, and two overlapping runs never get the same proposal. A proposal still undecided after `PM_CARD_RESEND_HOURS` (default 24; 0 = never) is
   handed out once more as a reminder. The plain `ListPendingApprovals` still answers "what is waiting".
3. **A person presses Approve** on the card in Teams; the flow calls `CardAction` with their email as the approver.
4. **Approving a brief posts it** through P1's publish flow to that channel, and only to an allowlisted one.

## Running it

```bash
# make the brief for a channel and look at it, proposing nothing
uv run python scripts/run_channel_brief.py --channel p1-agent-test --kind morning --dry-run
# propose it (a card arrives through the approvals flow)
uv run python scripts/run_channel_brief.py --channel p1-agent-test --kind morning --db data/pm.db
# schedule both real channels (the sample project is not scheduled unless --with-sample-project)
uv run python scripts/run_scheduler.py --channel-briefs p1-agent-test,teams-agent-test --db data/pm.db
```

Settings: `PM_CHANNEL_BRIEFS`, `PM_OUTCOMES_DIR`, `PM_CHANNEL_BRIEF_LINES`, `PM_CHANNEL_BRIEF_LABEL` (see `.env.example`). Posting for real needs
`TEAMS_PUBLISHER_MODE=power_automate` and `POWER_AUTOMATE_FLOW_URL` (the same publish flow P1 uses).

## What it does not do

It does not read a real tracker or code host (there is none: those are seeded mocks by design), so it says nothing about sprint scope or commits.
Its "promises" use P2's existing commitment heuristic, which misses some phrasings ("is planned by Monday"); every one is shown verbatim with its
author so a reader can judge it.
