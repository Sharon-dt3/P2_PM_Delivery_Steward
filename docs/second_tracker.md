# A second P2 for a second tracker

One P2 reads one tracker (`PM_TRACKER`). To have Jira and Azure DevOps live at once, a second P2 runs from its own folder, reads the other tracker, and posts mainly
what is built from it. The first P2 is not changed.

## What the second one does

| Job | First P2 | Second P2 (`--tracker-only`) |
|---|---|---|
| End-of-day summary (`PM_EVENING_FROM_TRACKER=1`): its tracker's changes, then the chat | yes | yes (replaces its tracker-changes post) |
| Tracker and risk batches proposed from the chat | yes | **no**: they would be raised twice |
| Morning brief (`PM_MORNING_FROM_TRACKER=1`): its tracker, then the chat | yes | yes (so a shared channel gets the chat part twice) |
| Separate tracker-changes post | only without the evening switch | only without the evening switch |
| Gap detection (proposals) | yes | yes |
| Weekly report (a draft, never sent) | yes | yes |

## What must be its own

| Thing | Why |
|---|---|
| Folder, and so its database, heartbeat and logs | proposals, catch-up and auto-approve are kept in the database |
| `PM_RISK_LOG_CSV` | the committed `risk_log/risks.csv` is the first P2's risk log |
| `PM_SUPABASE_MIRROR` and `PM_RISK_LOG_SYNC` off, no `SUPABASE_DB_URL` | the mirror and the sync would overwrite the first P2's copy |
| No tracker credentials for the other tracker | it cannot then read it by mistake |
| Dashboard on another port | approvals for the second one are made there or with `scripts/approve.py` |

The Teams approval cards come from the first P2's API, so the second one sends none.

## Which channel

Tracker changes compare the channel's morning (08:00 on the channel's clock) with five minutes after its evening summary. Pick a channel whose day covers the hours
in which the tracker moves, or the comparison is always quiet. The proof-of-concept loader dates its changes between 09:30 and 16:00 Colombo, so it needs a channel on
Colombo time.

## Setting it up

In the second folder:

```bash
uv run python scripts/setup_azure_devops_instance.py --from ../P2_PM_Delivery_Steward/.env
```

It copies only the settings the second one needs (never the Jira login, the Supabase address or the card API key), fixes the ones in the table above, writes an
empty risk log and an empty database, and prints names only. Then the scheduler and its page:

```bash
uv run python scripts/run_scheduler.py --tracker-only --tracker-delta --risk-gaps
uv run streamlit run app/approval_dashboard.py --server.port 8504
```
