# The end-of-day tracker delta, scheduled live

What changed in the tracker today, posted to a real channel a few minutes after that channel's evening summary. Opt-in.

| | |
|---|---|
| Turn it on | `--tracker-delta` on `scripts/run_scheduler.py`, or `PM_TRACKER_DELTA=1`. It needs `--channel-briefs`: it posts to the channels the briefs run for. With `--tracker-only` those channels are named but get no brief from their chat (docs/second_tracker.md). |
| When | 5 minutes after each channel's evening summary, in the channel's own timezone, on its working days (17:50 Colombo, 13:20 New York for the two test channels). |
| What | The tracker at the day's morning against the tracker now: **what shipped, what is newly blocked, what is still pending, what else changed**, and how many other open items did not change. Each item that changed is one line, however often it moved. |
| A quiet day | Nothing is proposed, nothing is posted, and the model is not called. A channel is not told "nothing changed" every evening. |
| Approval | It is proposed like every other post: a person approves the first, then the channel's auto-approve rule applies. Its title is "Tracker changes", so it is told apart from the evening summary. |
| Morning state | The day's stored morning snapshot if one exists, otherwise rebuilt from the tracker's transition history; the proposal says which. The evening state is read now and **not stored**. |
| Catch-up | A missed run is made up at the next scheduler start like the other jobs; a late one is held for a person. |

## It reports what moved, so something has to move

Nobody works in this tracker, so on most days nothing changes and the job stays silent. Items are created from the channel when a person approves a batch (they show as
"added"), and an operator can move one by hand, audited:

```bash
uv run python scripts/move_item.py --id PM-031 --to in_progress --by sharon --dry-run
uv run python scripts/move_item.py --id PM-031 --to in_progress --by sharon
```

`--dry-run` runs every check on a copy of the database. A real move is a transition with its time, so that evening's delta reports it, citing the item, and so does the weekly report.

## What it does not do

- Per-channel tracker snapshots: the tracker is one project-wide store, so every channel with the delta enabled is told about the same changes.
- Status changes proposed from chat. That is a larger feature; until then, moves come from a person or a real tracker adapter.
