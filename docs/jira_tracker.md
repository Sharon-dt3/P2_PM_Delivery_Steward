# The Jira tracker (read-only)

P2 used to read its delivery tracker only from its own seeded database (`TrackerMock`). `pm.adapters.jira_tracker.JiraTracker` is the real one: it
reads a Jira Cloud project through the same narrow `Tracker` interface, so nothing past the adapter knows Jira.

**It is read-only unless you say otherwise.** It reads with GET requests, and `create_item()` and `transition()` always raise
`TrackerReadOnlyError`. The one thing it can write is a comment, after a person approves it, and only in a project named in
`PM_JIRA_COMMENT_PROJECTS` (keys, never `*`). With none named, an approved proposal that would write is refused with that reason
and nothing in Jira changes. A comment is sent once and never retried, and is posted under the account of the API token.

## Turning it on

Nothing changes until you set it. The default is the mock.

```
PM_TRACKER=jira
JIRA_BASE_URL=https://yourcompany.atlassian.net
JIRA_EMAIL=...            # an account that can browse the project
JIRA_API_TOKEN=...        # an Atlassian API token; keep it in .env, never in chat
PM_JIRA_PROJECTS=RSA      # comma-separated project keys, or * for every project the account can browse (looked up from Jira, so a new project is picked up)
# PM_JIRA_TIMEZONE=Asia/Colombo       # the project's day, used for created dates and blocked_since
# PM_JIRA_STATUS_MAP=path/to/table.yaml   # a different status table
```

Check it first, read-only, before switching anything:

```
uv run python scripts/check_jira_tracker.py --projects RSA
uv run python scripts/check_jira_tracker.py --projects RSA --env-file ../P3_Agents/.env   # reuse another .env for the Jira settings
```

It prints how many items P2 would see, every Jira status in use and whether the table maps it, the sprints, the roster, and one item's status history.

## Statuses (PM-31)

P2 knows five statuses: `backlog`, `in_progress`, `blocked`, `in_review`, `done`. A Jira status is mapped to one of them **only** by the explicit table in
`config/jira_status_map.yaml`. A status the table does not list is passed on exactly as Jira spells it, and the snapshot shows it as **UNMAPPED** with that raw
value. It is never filed under the nearest status, and Jira's own categories (To Do, In Progress, Done) are not used to guess. The same table is applied to the
history, so an item rebuilt "as it stood this morning" uses the same words as today's.

DT3's mapping (decided 2026-10-26 and 2026-10-27): `In Discovery` is in progress, `Testing` is in review, `Parked` is blocked, and `Idea`, `In Analysis`, `Drafted`, `In Refinement` and `Ready`
are backlog (the stages before work starts). Anything else DT3 adds later shows as UNMAPPED until it is added to the table. `scripts/check_jira_tracker.py` lists every status in use and says
which ones the table does not cover.

Because those five and `To Do` are all backlog, a move between two of them (`Idea` to `Ready`) is not a change in P2's five-status view and is not reported. A move between different
P2 statuses is reported with Jira's own names, then P2's: `RDR-128 moved from In Discovery to Drafted (in_progress to backlog)`.

## What each P2 operation reads

| P2 | Jira |
|---|---|
| `list_items`, `get_item` | `GET /rest/api/3/search/jql` (with the change history) and `GET /rest/api/3/issue/{key}` |
| `list_transitions` | the issue's status changes, with timestamps (the full changelog is read when the search returns only part of it) |
| `list_comments` | `GET /rest/api/3/issue/{key}/comment`, rich text flattened to plain text |
| `list_sprints` | the Agile API: `GET /rest/agile/1.0/board` and `/board/{id}/sprint` |
| `list_assignees` | `GET /rest/api/3/user/assignable/multiProjectSearch` (people only; apps and inactive accounts are left out), **plus every person who owns an item, by the name Jira shows on the item**, so nobody who owns work appears in a post as a raw account id. An owner Jira gives no name for is not guessed at. |

Jira is asked for the same thing at most once a minute per process, so the jobs do not each re-read the project.

## Grouped moves in the tracker-changes post

Three or more items making the **same single move for the same owner** are one line that names them all: `5 items moved from In Discovery to Drafted (in_progress to backlog): RDR-128, RDR-129,
RDR-130, RDR-131, RDR-132. Owner: unassigned.` Each item is still grounded on its own line first; the grouped line is assembled by code from those facts, so every item is named exactly once. An item
that moved more than once, or whose change is not a status move, is never grouped, and fewer than three identical moves keep one line each.

## "Delivered" has a time limit, and unowned blocked items are Blockers

A tracker that says when an item became done (Jira does: the day it last moved into a done status, in the project's timezone) limits **Delivered** to items done on or after the start of the
current sprint, or in the last 7 days when no sprint is current; the brief then labels it `Delivered since 2026-10-26`. A tracker that does not say (the mock) is not limited, as before, and
an item whose done date is unknown is never hidden on a guess.

A blocked item **nobody owns** is not in anyone's section, so it is also said under **Blockers**: `RSA-91 (title): blocked in the tracker, and nobody is assigned.` It is not repeated if a risk entry
already names it, and it stays in the breakdown of items nobody owns.

## Which sprint is "the current one"

One team has one sprint at a time. Jira across several projects has several running at once, and the brief, the weekly report and the report's own recomputation each used to pick a different one, so
the weekly report disagreed with its own check and was refused. They now all use one rule (`pm/state/current_sprint.py`): of the sprints that cover the day, the one with the **most items**, then the
one that started first, then the lower id. When others were also running, the brief and the weekly report say so (without a number): "More than one sprint is under way across these projects". A
report about several teams cannot cover all their sprints at once, so for a real brief or weekly report set `PM_JIRA_PROJECTS` to one team's projects.

The weekly report's number check also treats a Jira key (`RSA-109`), the address a link points to, and a numeric sprint id (`Sprint 2 (1667)`) as names, not figures.

## Open items nobody owns, in the morning brief

On Jira there can be many (RSA alone has 78). Five or fewer are one line each, as before. More are **broken down by status with a count**, blocked first, then in progress, in review, backlog and any
UNMAPPED status (with its raw value), and **every item is listed** with its title and, with the links below, a link to its Jira page. Only a list longer than 100 lines is cut, and the cut says how
many are not listed. The lines are written by code from the recorded facts; no model words them.

## Links in P2's posts

With `PM_TRACKER=jira`, every item id in a post is written as a link to its Jira page: `[RSA-12](https://yourcompany.atlassian.net/browse/RSA-12)`. This applies to the tracker-changes
post, the end-of-day summary, the morning brief and the channel briefs (`pm/adapters/item_links.py`). The link is added to the finished text, after P2's grounding checks, so what was
checked is exactly what P2 wrote. Only ids of projects the tracker reads are linked (so `UTF-8` or `COVID-19` are left alone), existing markdown links are never touched, and with the
mock tracker the text is unchanged. The weekly report draft is not linked yet: its figures are recomputed from the text, and a link's digits would need care.

## What it cannot say

* An item belongs to the sprint Jira lists it in now (a carried-over item takes its active sprint, else the latest). An item in none is in the sprint `none`.
* A sprint with no start and end date is not listed, because P2's sprint needs both.
* `blocked_since` is the day of the latest move into a status the table maps to `blocked`; it is empty for anything not blocked now.
* Item ids are Jira keys (`RSA-12`). P2's commit reader still looks for `PM-` ids in commit messages (`pm.adapters.code_host_git`), so commits only link to Jira
  items once that pattern is made configurable. That is not done here.

## Not yet run in production

Written against Jira Cloud's documented shapes, tested against a simulated Jira (`tests/unit/test_jira_tracker.py`), and run read-only against DT3's RSA
project with `scripts/check_jira_tracker.py`. P2's live services still use the mock until `PM_TRACKER=jira` is set.
