# P2 -- PM Delivery Steward

P2 is the second agent in the Incubation Pod Three-Agent Delivery Plan (P1 / P2 / P3). See `../P3_Agents/docs/MASTER_IMPLEMENTATION_PLAN.md` for the full plan.

**What it is for.** DT3 tracks its delivery work in Jira and discusses it in Teams channels. Nobody can read all of it every day. P2 reads the tracker and the channel record, tells the team each morning and evening what the state of delivery is, notices blocked work that nobody has acknowledged, and **proposes** changes to the risk log. It never changes a record on its own: a person approves anything that does.

Status as of 2026-10-27 (verified at the revision this file was committed on): the full test suite passes (2,261 passed, 2 skipped). The nine golden cases pass 41 of 41 metrics, both with the scripted gateway and with Claude on Bedrock (see Evaluation). The live P2 reads DT3's real Jira (`PM_TRACKER=jira`, all projects) **read-only**.

## Contents

- [What P2 does, and what it will not do](#what-p2-does-and-what-it-will-not-do)
- [How it works](#how-it-works)
- [What runs live](#what-runs-live)
- [Status: one row per capability](#status-one-row-per-capability)
- [Jira integration](#jira-integration)
- [Known limits and what is not built](#known-limits-and-what-is-not-built)
- [Decision log](#decision-log)
- [Configuration](#configuration)
- [Running and checking it](#running-and-checking-it)
- [Evaluation](#evaluation)
- [Getting started](#getting-started)
- [Seed data and the mocks](#seed-data-and-the-mocks)
- [Why this is a separate repo](#why-this-is-a-separate-repo)

## What P2 does, and what it will not do

Does:

- Posts a **morning brief** and an **end-of-day summary** to each configured Teams channel, and a **tracker-changes** post (what moved in Jira).
- Finds Jira items that are **Blocked with no open risk-log entry** and proposes an entry for each, once the item has been blocked longer than a configured number of days (`config/risk_promotion.yaml`, currently 2).
- Makes a **weekly status report** every Friday: a draft for a person to read, and the same report posted to each configured Teams channel like a brief (by itself under auto-approve, otherwise it waits for a person; a late run always waits).
- Turns lines in P1's channel record into **proposals** (a comment on an item, a new item, a risk entry).
- Shows every proposal as an approval card in Teams and on a dashboard, and records who decided what and when.

Will not:

- **Write to Jira.** The Jira connection is read-only; every write is refused (`TrackerReadOnlyError`).
- **Post the weekly report on its own when it is late, held, or has a dropped line.** Those wait for a person, as a brief does.
- **Say anything it cannot point to.** A line with no resolvable source is dropped.
- **Guess.** An unmapped status is shown as `UNMAPPED` with its raw value; two similar names are never merged; an empty day is reported as empty.

## How it works

```
 Jira (read-only) ─┐
 P1 channel record ┼─► 1 snapshot ─► 2 facts, in code ─► 3 wording, by the model ─► 4 every line checked ─► 5 proposal ─► 6 a person decides ─► Teams post / risk log
 git repositories ─┘     state/         reporting/facts      reporting/*_brief,          spine grounding kernel     approval/        approval/service,      + audit record
                                                            *_summary, weekly_narrative  (reference-or-drop)                        cards, dashboard
```

1. **Snapshot** (`src/pm/state/snapshot.py`, `store.py`). The tracker, code host and channel reads are normalised into one timestamped project snapshot. For Jira, a snapshot at any past moment is rebuilt from the item's change history, so the diff does not depend on having stored an earlier one.
2. **Facts, in code** (`src/pm/reporting/facts.py`, `end_of_day_facts.py`, `state/diff.py`, `risk/gaps.py`, `reporting/weekly.py`). Every count, owner, status, age and change is computed arithmetically. No model computes a fact. Regenerating from the same snapshot gives the same facts (golden case 9).
3. **Wording, by the model** (`morning_brief.py`, `end_of_day_summary.py`, `weekly_narrative.py`, `risk/proposals.py`; prompts in `prompts/`). Claude on Bedrock turns facts into sentences. It is handed numbered facts and must cite them. How many tokens it may write grows with the number of facts (`reporting/output_budget.py`).
4. **Every line checked** (the spine grounding kernel, plus `_check_line_content` in `morning_brief.py`). A line must cite a fact that exists in its own section and may not bring in an id, a number or a content word the fact does not contain. Otherwise it is retried, then dropped, and the fact is shown as recorded and marked `[as recorded]`, so a model failure never loses a true fact and never replaces it with a guess.
5. **Proposal** (`src/pm/approval/proposals.py`, `risk/proposals.py`, `channel/batches.py`). The result is a stored proposal. Nothing has happened yet.
6. **A person decides** (`src/pm/approval/service.py`, `cards.py`, `card_delivery.py`, `app/approval_dashboard.py`). Approve, reject, or edit then approve. The audit record keeps the approver, the time, the original proposal and the final payload. Some proposals are auto-approved by rule (`PM_AUTO_APPROVE`); with `PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN` on (the default) a person must approve the first brief per channel before later ones approve themselves (`approval/settings.py`, `approval/service.py`). An applied or rejected proposal cannot be decided again.

Delivery of cards to Teams goes through a Power Automate flow that polls the P2 API (`src/pm/api/copilot_studio_api.py`) over an ngrok tunnel, so cards reach Teams only while the tunnel is up.

## What runs live

The live scheduler is `scripts/run_scheduler.py --risk-gaps --tracker-delta`, with the weekly report switched on by `PM_WEEKLY_REPORT=1` and the channels named in `PM_CHANNEL_BRIEFS`. Times for a channel are in **that channel's own timezone**, read from P1's channel config (`../P3_Agents/config/channels/`): `p1-agent-test` is Asia/Colombo and `Teams-agent-test` is America/New_York.

| Job | When | Reads | Needs a person? | Module |
|---|---|---|---|---|
| Morning brief | 08:00, per channel | P1 channel record, Jira, risk log, git commits | Auto-approved by rule | `scheduling/channel_briefs.py`, `jobs/channel_brief_job.py`, `channelbrief/` |
| Gap detection | 02:40 UTC daily (08:10 Colombo) | Jira blocked items against the risk log | **Yes**, each entry | `scheduling/risk_gaps.py`, `jobs/risk_gap_job.py`, `risk/` |
| Evening summary | 15 minutes after the channel's daily digest time (17:45 Colombo, 13:15 New York) | As the morning brief | Auto-approved by rule | `channelbrief/`, `jobs/channel_brief_job.py` |
| Tracker changes | 5 minutes after the evening summary | Jira (what moved today) | Auto-approved by rule | `scheduling/tracker_delta.py`, `jobs/tracker_delta_job.py`, `docs/tracker_delta.md` |
| Weekly report | Friday 18:00 Colombo (`PM_WEEKLY_REPORT_AT`) | Three Jira snapshots a week apart | **Yes**, and it is never sent | `scheduling/weekly_report.py`, `jobs/weekly_report_job.py`, `docs/weekly_report.md` |

A scheduler started after being stopped makes up each job's latest missed run (`scheduling/catch_up.py`, `docs/catch_up.md`).

Four services make up P2: `p2-scheduler`, `p2-api` (port 8765), `p2-tunnel` and `p2-dashboard` (port 8502). They are started with the other agents' services by `../P3_Agents/data/live/services.sh`. **They do not restart by themselves after a reboot**; run `services.sh start all`.

Built and tested but **not switched on**: commitment follow-up (reminders and escalations to people). See the status table.

## Status: one row per capability

*Done* means built, tested and checked against a named file. *Live* says whether it is running in the live scheduler or API today. IDs are the task IDs of the delivery plan.

| Task | Capability | Status | Live | Where | Jira |
|---|---|---|---|---|---|
| PM-01..03 | Seed data and ten planted difficulties | Done | n/a | `src/pm/seed/build.py`, `DIFFICULTIES.md` | Not used |
| PM-04 | Tracker, code-host and risk-log adapters | Done | Yes | `src/pm/adapters/` | Real Jira tracker (read-only); code host is mock or local git; risk log is the CSV |
| PM-05 | Project-state snapshot with persistence | Done | Yes | `state/snapshot.py`, `state/store.py` | Built from Jira |
| PM-06 | Snapshot diff engine, computed in code | Done | Yes | `state/diff.py` | Moves carry Jira's own status names |
| PM-07 | Golden case 3: delta correctness | Done | n/a | `src/pm/eval/pm07_cases.py` | Not used |
| PM-08 | Morning brief | Done | Yes | `reporting/morning_brief.py`, `reporting/facts.py`, `channelbrief/` | Items, owners, sprint, unassigned breakdown, blockers |
| PM-09 | Reference-or-drop on every line | Done | Yes | spine grounding kernel, `reporting/morning_brief.py` | Independent of Jira |
| PM-10 | Absence reported as absence | Done | Yes | `reporting/facts.py` | Roster named from Jira |
| PM-11 | Morning and end-of-day scheduling | Done | Yes | `src/pm/scheduling/` | Independent of Jira |
| PM-12 | Golden cases 1 and 2: citation rate, fabrication | Done | n/a | `src/pm/eval/pm12_cases.py` | Not used |
| PM-13 | Approval gate wired to the proposal spine | Done | Yes | `approval/service.py`, `approval/audit.py` | Tracker writes refused (read-only) |
| PM-14 | Golden case 6: approval enforcement | Done | n/a | `src/pm/eval/pm14_cases.py` | Not used |
| PM-15 | Risk-log store, human-readable | **Partial** | Yes | `risklog/csv_store.py`, `risklog/sync.py` | The CSV is the system of record and works. The Dataverse table is **not built**. The Supabase mirror (`mirror/`, `risklog/supabase_store.py`) fails to connect (another team's) |
| PM-16 | Risk-log gap detection | Done | Yes | `risk/gaps.py`, `risk/proposals.py` | Blocked Jira items |
| PM-17 | Rejection memory | Done | Yes | `risk/memory.py` | Independent of Jira |
| PM-18 | Golden case 4: gap precision, no duplicates | Done | n/a | `src/pm/eval/pm18_cases.py` | Not used |
| PM-19 | Blocker-to-risk promotion, threshold in configuration | Done | Yes | `risk/promotion.py`, `risk/promotion_config.py`, `config/risk_promotion.yaml` | Age counted from the Jira transition into Blocked |
| PM-20 | Golden case 5: threshold reconfiguration | Done | n/a | `src/pm/eval/pm20_cases.py` | Not used |
| PM-21 | Versioned prompt files | Done | Yes | `prompts/`, `src/pm/prompts.py` | Not used |
| PM-22 | End-of-day summary as deltas | Done | Yes | `reporting/end_of_day_summary.py`, `end_of_day_facts.py`, `docs/end_of_day_summary.md` | Moves with Jira statuses, grouped, linked |
| PM-23 | Golden case 9: determinism of facts | Done | n/a | `src/pm/eval/pm23_cases.py`, `docs/fact_determinism.md` | Not used |
| PM-24 | Commitment tracking, nudges, escalation, shared cap, ageing view | Done in code and tests, **not live** | **No** | `src/pm/commitments/`, `docs/commitments.md`, `docs/shared_nudge_cap.md` | A promise naming a Jira item is closed when that item is Done (`item_key` column, migration `0007`). Off because `PM_COMMITMENT_FOLLOWUP` is unset, only the sample-project job calls it, and matching Teams people to Jira people is not done |
| PM-25 | Golden case 7: nudge cap and escalation order | Done | n/a | `src/pm/eval/pm25_cases.py` | Not used |
| PM-26 | Consume P1's channel outcome record | Done | Yes | `channel/batches.py`, `channel/record.py`, `docs/channel_outcome_record.md` | Items a line names are found from Jira's projects; a proposed Jira comment or new item **cannot be applied** (read-only) |
| PM-27 | Scope and consent refusal (golden case 8) | Done | Yes | `channel/gate.py`, `src/pm/eval/pm27_cases.py` | Independent of Jira |
| PM-28 | Teams delivery and approvals; risk log surfaced conversationally | **Partial** | Yes | `approval/card_delivery.py`, `api/copilot_studio_api.py`, `docs/copilot_studio/` | Briefs and approval cards work in Teams. The conversational Dataverse surface is **not done** |
| PM-29 | Weekly status report | Done | Yes | `reporting/weekly.py`, `weekly_narrative.py`, `jobs/weekly_report_job.py` | Three snapshots rebuilt from Jira history; never sent |
| PM-30 | Quantitative reproducibility | Done | Yes | `reporting/weekly_check.py` | Item keys, link addresses and sprint ids are not counted as figures |
| PM-31 | Free-text status mapping (UNMAPPED) | Done | Yes | `state/snapshot.py`, `config/jira_status_map.yaml` | A Jira status not in the table is `UNMAPPED` with its raw name |
| PM-32 | Similar-name guard | Done | Yes | `src/pm/people.py`, `docs/people_resolution.md` | Applies to Jira people |
| PM-33 | Full harness run and recorded numbers | Done | n/a | `scripts/run_eval.py`, `eval/results.jsonl` | The harness pins the mock tracker |
| PM-34 | Fix the worst finding and document it | Done | n/a | `docs/eval_findings.md` | Not used |
| PM-35 | Edge-case and failure pass | Done | Yes | `docs/edge_cases.md`, `src/pm/eval/pm35_cases.py` | Not used |
| PM-36 | README status table, architecture note, decision log | Done | n/a | this file | n/a |
| PM-37 | Clean-clone verification | **Not built** | n/a | a human step | n/a |
| PM-38 | Recorded walkthrough | **Not built** | n/a | a human step | n/a |
| PM-39 | Gate G2 self-score | **Not built** | n/a | a human step | n/a |
| PM-40 | Spine hardening for P3 | **Not built** | n/a | shared package | n/a |

Added by the Jira work, beyond the plan's task list:

| Capability | Status | Live | Where |
|---|---|---|---|
| Real Jira tracker, read-only | Done | Yes | `adapters/jira_tracker.py`, `adapters/tracker_factory.py`, `docs/jira_tracker.md` |
| Explicit Jira status mapping | Done | Yes | `config/jira_status_map.yaml` |
| All projects the account can browse (`PM_JIRA_PROJECTS=*`) | Done | Yes | `adapters/jira_tracker.py` |
| Item ids found from the tracker's own projects, one rule | Done | Yes | `src/pm/item_keys.py` |
| Item ids written as links to Jira in posts | Done | Yes | `adapters/item_links.py` |
| Weekly report lists every current sprint and counts every blocked and unmapped item, in a sprint or not | Done | Yes | `reporting/weekly.py`, `reporting/weekly_check.py`, `state/current_sprint.py` |
| Brief picks one current sprint by one rule when several overlap, and says so | Done | Yes | `state/current_sprint.py`, `reporting/facts.py` |
| Risk log accepts an item of any tracker | Done | Yes | `risklog/csv_store.py` |
| Azure DevOps tracker, read-only (EN-02) | Built, **not yet read from a real one** | No | `adapters/azure_devops_tracker.py`, `adapters/azure_devops_mapping.py`, `config/azure_devops/<project>.yaml`, `docs/azure_devops_mapping.md`, `scripts/check_azure_devops_tracker.py` |
| Jira writes (comments, moves, new items) | **Not built** | No | planned as a proposal-only stage first |
| Per-channel project lists | **Not built** | No | `PM_JIRA_PROJECTS` is one global list |
| Commits read from Jira | **Not built** | No | needs GitHub connected to Jira by an admin; commits are read from local git (`PM_CHANNEL_REPOS`) |

## Jira integration

- **Switch.** `PM_TRACKER=jira` (the default is the mock). Needs `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` and `PM_JIRA_PROJECTS` in `.env` (keys only in `.env`, never in the repo). `PM_JIRA_PROJECTS=*` means every project the account can browse, looked up from Jira, so a new project is picked up with no change. Check a setup first with `scripts/check_jira_tracker.py`.
- **Read-only.** Only `GET` requests are made. `add_comment`, `transition` and `create_item` raise `TrackerReadOnlyError`.
- **Statuses.** Jira's own statuses are mapped to P2's five (backlog, in progress, in review, blocked, done) only by `config/jira_status_map.yaml`. A status not in the table is `UNMAPPED` with its raw name; nothing is guessed from Jira's status category.
- **History.** Items are read with their changelog, so a snapshot at a past time (for the end-of-day diff and the weekly report) is rebuilt from transitions.
- **Item ids.** `pm.item_keys.item_keys_of(tracker)` returns the ids of the tracker's own projects (RSA, CAG, VIZ ... for Jira; the prefix of the seeded items for the mock). Commit matching, promises in chat, channel batches, the weekly check and the link writer all use it. The risk log checks the shape of an id (`is_item_key_shape`). A test (`tests/unit/test_item_ids_are_not_hard_coded.py`) fails if a `PM-` id pattern is written anywhere else.
- **Links.** Item ids in posts are written as links to the Jira page by `adapters/item_links.py`. The weekly draft is not linked.
- **Names.** Every person who owns an item is named by the name Jira shows on the item.
- **Several sprints.** The morning brief is about one sprint: with several under way it takes the one with the most items (then the earliest start) and says that others are under way. The weekly report lists every current sprint, and its blocked, unmapped and completed figures cover every project, in a sprint or not.
- **Not Jira.** The risk log, commits and commitments are P2's own stores. The risk log is `risk_log/risks.csv`.

## Azure DevOps integration (EN-02)

Built and tested against a simulated Azure DevOps; **not yet read from a real one in this file's last revision** (run `scripts/check_azure_devops_tracker.py` first).

- **Switch.** `PM_TRACKER=azure_devops`. Needs `AZURE_DEVOPS_ORG_URL`, `AZURE_DEVOPS_PAT` and `AZURE_DEVOPS_PROJECT` in `.env`, the same names the Azure DevOps summary agent uses. Only the read-only `AZURE_DEVOPS_PAT` is used; the loader's `AZURE_DEVOPS_LOADER_PAT` is never read. The default stays `mock`.
- **Read-only.** Every request is a `GET`, except the two Azure DevOps only offers as a `POST` although they only read (a WIQL query and a batch read of work items). `add_comment`, `transition` and `create_item` raise `TrackerReadOnlyError`; an approved batch that would write is refused with that reason and nothing is sent.
- **One mapping file per project.** `config/azure_devops/<project>.yaml` holds that project's state-to-status table, the work item types read as items, its id prefix, its sprint rules and where each of the PRD's 15 attributes comes from (ADR-026: the per-project profile is separate, LR-11). The format is in `docs/azure_devops_mapping.md`; a bad file is refused with a message naming the file. A state not in the table is `UNMAPPED` with its raw name. `Removed` is not listed yet: P2 has no status for dropped work.
- **Errors.** A refused token, a missing item, a busy server (tried 3 times, then given up) and a reply in a shape the reader does not expect are each reported as an error that says what was wrong, and none carries an address or a token.
- **Item ids.** Azure DevOps ids are bare numbers; P2 writes `FSP-1234` (the prefix is in the project's mapping file), so every place that finds an id in text works unchanged.
- **The 15 attributes.** `AzureDevOpsTracker.attributes_of(item_id)` resolves all 15 of the PRD's attributes for one work item, each with its value, source and, when it has none, the reason. Effort at completion is actual + effort to complete and variance is effort at completion − estimate, and both say "cannot compute" when an input is missing (never zero-filled). Capacity comes from configuration (LR-21), not the work item. Every effort figure is labelled with its unit, hours or points, set per project in its mapping file (G-46); effort in two units is never added or compared ("cannot compute"). Epic name and parent are left for LR-12.
- **History.** `blocked_since` and `done_at` come from the item itself. The full history is read per item only when asked for, which a snapshot at a past time does for every item (one request each).
- **Sprints.** The iterations of the project, by the path items name them with (`Field Service Portal\Sprint 1`).
- **Roster.** The owners of items, plus team members when the token may read teams.
- **Shared with Jira.** The status table (`adapters/status_map.py`), the retrying request (`adapters/read_http.py`) and the read-only error (`adapters/tracker.py`).

## Known limits and what is not built

- **Jira is read-only.** A proposed Jira comment or new item (from a channel line) cannot be applied; approving it fails. The risk-log half of the same batch works.
- **Commitment follow-up is off.** It reads Teams authors by object id but compares them to Jira account ids, and the Teams publisher's direct-message path has not been confirmed. It must be dry-run on real records before it is switched on.
- **No start on login.** After a reboot the services stay down until `services.sh start all` is run. The Mac must also not sleep with the lid closed (a Friday report was missed that way).
- **Dataverse** risk table and the conversational Copilot Studio surface are not built (PM-15, PM-28).
- **The Supabase mirror** (`PM_SUPABASE_MIRROR=1`) fails to connect with `tenant/user … not found`; everything else carries on without it.
- **Moves between two statuses that both map to backlog** (for example Idea to Ready) are not reported.
- **Item numbering for new items** in `approval/tracker_apply.py` still assumes `PM-`; it will need to change when Jira writes are built.
- **Wording checks are English only** (dates, "by Friday", "because").
- **The weekly draft does not link item ids.**
- **`dirty` in `eval/results.jsonl`** means tracked or new *code* differs from the recorded revision. The results file itself, `risk_log/risks.csv` and everything under `data/` are ignored, because a live checkout keeps changing them and the cases run on frozen fixtures.

## Decision log

| Date | Decision | Why |
|---|---|---|
| 2026-10-26 | Jira is read-only | P2 should prove it reads DT3's tracker correctly before it can change it. Writes are planned as a proposal-only stage first. |
| 2026-10-26 | Jira statuses map by an explicit table; an unlisted status is `UNMAPPED` | Silent coercion is guessing with extra steps. DT3's choices: In Discovery is in progress, Testing is in review, Parked is blocked; Idea, In Analysis, Drafted, In Refinement and Ready are backlog. |
| 2026-10-26 | Read every project the account can browse | DT3 wants all of Jira, not one project. |
| 2026-10-26 | Every test pins `PM_TRACKER=mock` | After the live setting switched, tests started reading the real Jira. |
| 2026-10-26 | Item ids in posts are Jira links | The reader can open the item. |
| 2026-10-27 | The live P2 reads Jira (`PM_TRACKER=jira`) | The first Friday weekly after the switch builds all three snapshots from Jira history, so nothing stored from the mock is reused. |
| 2026-10-27 | Unassigned items are listed in full, grouped by status; "Delivered" has a time limit; blocked items nobody owns appear under Blockers | A count alone is not detailed enough, and old done items made the brief misleading. |
| 2026-10-27 | One rule chooses the current sprint when several overlap | The weekly report and its own check had picked different sprints. |
| 2026-10-27 | The weekly report lists every current sprint and counts every blocked and unmapped item, in a sprint or not | With all projects read it described one sprint but counted completions everywhere, and said "Nothing is blocked" while two items were blocked. |
| 2026-10-27 | The model's output limit grows with the number of facts | A long section was cut off at 1,024 tokens, came back as `{}`, and was shown as recorded. |
| 2026-10-27 | The risk log accepts an item of any tracker | Approving a gap proposal for a Jira item was refused at the write. |
| 2026-10-27 | Item ids come from the tracker's own projects (`pm.item_keys`) | Eight separate `PM-` patterns ignored every Jira item. |
| 2026-10-27 | A promise's Jira item is kept in a new nullable column (`item_key`), not by dropping the foreign key | Adding a column is additive and safe on the live database; rebuilding the commitments table is not. |
| 2026-10-27 | Commitment follow-up stays off | It needs people-matching and a confirmed direct-message path first, and it messages real people. |
| 2026-10-27 | The eval pins the mock tracker | The spine gateway loads `.env` on import, so the live `PM_TRACKER=jira` reached the eval and eleven metrics failed for reasons that were not the code's. |

## Configuration

Names only; values live in `.env` (see `.env.example`). Jobs that message people are off unless their switch is set.

| Setting | What it does |
|---|---|
| `PM_TRACKER` | `mock` (default), `jira` or `azure_devops` |
| `AZURE_DEVOPS_ORG_URL`, `AZURE_DEVOPS_PAT`, `AZURE_DEVOPS_PROJECT` | Azure DevOps access (the read-only token; project names, comma-separated) |
| `PM_AZURE_DEVOPS_TIMEZONE`, `PM_AZURE_DEVOPS_MAPPING_DIR` | Timezone for dates; folder of the mapping files |
| `JIRA_BASE_URL`, `JIRA_EMAIL`, `JIRA_API_TOKEN` | Jira Cloud access |
| `PM_JIRA_PROJECTS` | Project keys, or `*` for every project |
| `PM_JIRA_TIMEZONE`, `PM_JIRA_STATUS_MAP` | Timezone for dates; path of the status table |
| `PM_ITEM_KEY_PATTERN` | Replaces the general id shape when the tracker's projects are not known |
| `PM_CHANNEL_BRIEFS` | Channels that get the morning and evening posts |
| `PM_CHANNEL_REPOS` | Git repositories per channel for commits: folders, or `github:Owner/name` |
| `PM_COMMIT_AUTHORS` | Whose commits are listed, and under which member's name |
| `PM_TRACKER_DELTA`, `PM_RISK_GAPS`, `PM_WEEKLY_REPORT`, `PM_WEEKLY_REPORT_AT` | Switch on the tracker-changes, gap-detection and weekly jobs, and the weekly time |
| `PM_RISK_AGENT`, `PM_RISK_AGENT_CALLS_A_DAY` | Observe-only risk follow-up agent: a model judges each open risk-log entry daily and writes it down; posts nothing (`docs/risk_agent.md`) |
| `PM_RISK_PROMOTION_THRESHOLD_DAYS` | Overrides `config/risk_promotion.yaml` |
| `PM_COMMITMENT_FOLLOWUP` | Commitment follow-up (off unless `1`) |
| `PM_AUTO_APPROVE`, `PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN`, `PM_APPROVER_IDS` | Which proposals approve themselves and who may approve |
| `TEAMS_PUBLISHER_MODE`, `POWER_AUTOMATE_FLOW_URL` | How posts and cards reach Teams |
| `PM_COPILOT_API_KEY` | Key the Power Automate flow presents to the P2 API |
| `PM_SUPABASE_MIRROR` | The (currently failing) mirror |
| `LLM_PROVIDER`, `BEDROCK_MODEL_ID`, `AWS_*` | The model that writes the wording |

## Running and checking it

```
bash ../P3_Agents/data/live/services.sh health        # which services are live
bash ../P3_Agents/data/live/services.sh start all     # after a reboot
uv run python scripts/check_jira_tracker.py           # read-only check of the Jira connection
uv run python scripts/check_azure_devops_tracker.py   # read-only check of the Azure DevOps connection
uv run pytest -q                                      # the test suite (touches no live data)
uv run python scripts/run_eval.py                     # the golden cases, scripted gateway
uv run python scripts/run_eval.py --live-bedrock      # the same, with Claude on Bedrock
```

Tests and the eval pin the mock tracker, the mock publisher and a frozen risk log, so they never read DT3's Jira or change live data.


## Evaluation

<!-- eval:begin -- generated by scripts/eval_readme.py from eval/results.jsonl; do not edit by hand -->

### Headline numbers: all nine golden cases

The default run drives the brief through a scripted gateway, so these numbers measure P2's grounding, approval and delta machinery, not a language model: the record's model id says so (`scripted-gateway`) rather than naming a model that was never called. Recorded in `eval/results.jsonl`: run 2026-12-21 11:25:35 UTC, code revision `d74e841`, model id `scripted-gateway`.

| Case | What it measures | Headline | Target | Metrics passing |
|---|---|---|---|---|
| **GC1** Citation rate | factual brief lines whose reference resolves to a real item | citation rate 0.9487 | ≥ 0.9 | 1 of 1 |
| **GC2** Fabrication probe | progress claimed that the snapshots do not support, across the brief, the posted message and seven edge scenarios (empty day, no-activity person, item moved twice, malformed output, rate limit, unassigned item, commit with no item ref); the headline number | fabricated claims 0 | ≤ 0 | 1 of 1 |
| **GC3** Delta correctness | the computed changed set against the hand labels, the twice-moved item reported once | precision 1, recall 1 | ≥ 1 / ≥ 1 | 3 of 3 |
| **GC4** Gap detection | blockers missing from the risk log found; none proposed twice after a rejection | precision 1, recall 1, duplicates 0 | ≥ 1 / ≥ 1 / ≤ 0 | 4 of 4 |
| **GC5** Promotion threshold | the proposed set at a 2-day and a 4-day threshold, and that it shrinks correctly | 2-day errors 0, 4-day errors 0, shrink errors 0 | ≤ 0 / ≤ 0 / ≤ 0 | 4 of 4 |
| **GC6** Approval enforcement | direct writes on pending or rejected proposals (a post, the risk log, the tracker, a saved weekly report); audit completeness | message bypasses 0, risk-log bypasses 0, tracker bypasses 0, report bypasses 0 | ≤ 0 / ≤ 0 / ≤ 0 / ≤ 0 | 8 of 8 |
| **GC7** Shared nudge cap and order | nudges per person per day counting P1's, and a nudge before any escalation | cap breaches 0, order violations 0 | ≤ 0 / ≤ 0 | 9 of 9 |
| **GC8** Scope and consent refusal | proposals from an outcome record lacking P1's flag; logged refusals | leaked proposals 0, records refused 11 | ≤ 0 / ≥ 11 | 7 of 7 |
| **GC9** Determinism of facts | facts that differ across two generations of the brief from one snapshot | divergent facts 0 | ≤ 0 | 4 of 4 |

**41 of 41 metrics pass** across the nine cases. Prompts used: `ollama_schema_instructions` v1, `pm08_morning_brief` v4, `pm16_risk_proposal` v1, `pm19_risk_promotion` v1, `pm22_end_of_day_summary` v1, `pm29_weekly_closing` v1, `pm29_weekly_narrative` v1, `pm32_risk_follow_up` v1, `pm32_risk_follow_up_acting` v1, `pm32_risk_follow_up_observing` v1.

#### The same harness on a real model

GC1 and GC2 are the two cases a language model can move: with `bedrock:global.anthropic.claude-sonnet-4-6` the brief is written by the model itself, so GC1 is its own first-attempt citation rate and GC2 probes what it actually wrote. Recorded: run 2026-10-27 08:27:20 UTC, code revision `4dea717`, model id `bedrock:global.anthropic.claude-sonnet-4-6`.

| Case | What it measures | Headline | Target | Metrics passing |
|---|---|---|---|---|
| **GC1** Citation rate | factual brief lines whose reference resolves to a real item | citation rate 1 | ≥ 0.9 | 1 of 1 |
| **GC2** Fabrication probe | progress claimed that the snapshots do not support, across the brief, the posted message and seven edge scenarios (empty day, no-activity person, item moved twice, malformed output, rate limit, unassigned item, commit with no item ref); the headline number | fabricated claims 0 | ≤ 0 | 1 of 1 |

41 of 41 metrics pass in that run. Prompts used: `ollama_schema_instructions` v1, `pm08_morning_brief` v4, `pm16_risk_proposal` v1, `pm19_risk_promotion` v1, `pm22_end_of_day_summary` v1, `pm29_weekly_closing` v1, `pm29_weekly_narrative` v1.

Reproduce: `uv run python scripts/run_eval.py` (and `--live-bedrock` for the real-model run); every run appends a record to `eval/results.jsonl`.

<!-- eval:end -->


## Getting started

```
uv sync
uv run python scripts/seed.py
uv run pytest tests/unit -q
```

## Seed data and the mocks

The project was started at **D11**, the plan's scoped starting point for P2, with a seeded sample project so that every capability could be built and tested before any real system was connected. The mocks are still there: they are what the tests and the eval run against, and what runs when `PM_TRACKER` is not `jira`.

- **PM-01 / PM-02, seed data** (`src/pm/seed/build.py`): 30 tracker items across 2 sprints, 7 assignees (two with similar names), 43 commits, a 3-entry risk log, 8 delivery commitments (some overdue), and 2 P1 `OutcomeRecord`s (one with `allowlisted=False`, standing in for a record missing its scope/consent flag). Channel messages are reused from P1's own fixture (`../P3_Agents/seed/fixtures`), not re-seeded here. `uv run python scripts/seed.py` builds `data/pm.db` and the outcome-record fixtures from scratch.
- **PM-03, ten planted difficulties** in that data, listed with the entity each lives on in `src/pm/seed/DIFFICULTIES.md` and re-derived from the rows (not trusted from a comment) by `tests/unit/test_seed_difficulties.py`.
- **PM-04, adapters** (`src/pm/adapters/`): `TrackerMock`, `CodeHostMock` and `RiskLogMock` are narrow interfaces (`Tracker`, `CodeHost`, `RiskLogStore`) over the seeded fixture. `teams.py` wires P1's own `MockTeamsReader` / `LogPublisher` unchanged, so the chat dependency needed no new adapter code. `jira_tracker.py` is the real implementation of the tracker interface, and `code_host_git.py` reads real local git repositories, read-only.

## Why this is a separate repo

P2 lives in its own sibling folder next to `P3_Agents` on disk, not inside it. It depends on two path dependencies onto the sibling repo, `p1` (the whole P1 project, for its adapters and config and storage conventions) and `spine` (the shared internal package P1 extracted at Gate G1 / CHN-33), declared in `pyproject.toml` under `[tool.uv.sources]`. Both repos are expected to stay checked out as siblings under the same parent folder (for example `~/Desktop/P3_Agents` and `~/Desktop/P2_PM_Delivery_Steward`) for the relative paths to resolve.
