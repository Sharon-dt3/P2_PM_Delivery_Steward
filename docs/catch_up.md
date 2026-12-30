# Catch-up on startup

APScheduler keeps its schedule in memory. A fire time that passes while the scheduler is stopped is not late, it is forgotten (the 6-hour misfire grace only
covers a process that was running but delayed). So a scheduler stopped on Friday afternoon and started on Saturday used to skip Friday without saying so.

`scripts/run_scheduler.py` now makes up what was missed when it starts. Mechanism: `packages/spine/src/spine/scheduling/catchup.py`. P2's decisions:
`src/pm/scheduling/catch_up.py`. Tests: `tests/unit/test_catch_up.py`.

## What it does

1. Every scheduled run that finishes is recorded in a `scheduler_runs` table in the scheduler's own database (`--db`), under the moment it was *scheduled for*.
2. At startup, for each cron job (the sample project's morning brief and end-of-day summary, each real channel's morning and evening brief, the weekly report), it finds
   the job's **latest** fire time inside the lookback window. If no finished run is recorded for it, the job is run once, now, with `moment=` that scheduled time, so it
   does Friday's work and not Saturday's.
3. The makeup runs go to the scheduler's own threads, so a slow model never holds up startup. The banner says what is being made up.

## Rules, and why

| Rule | Why |
|---|---|
| **The first start only arms the ledger.** Only fire times after it was armed are ever made up. | The first start after installing cannot know whether this morning's brief already ran; re-running it would duplicate work. It also means **a stop that happened before the first catch-up start cannot be made up automatically**. |
| **Only the latest missed run of each job.** | A morning brief for Thursday, made on Saturday, is noise. |
| **Within `PM_CATCH_UP_HOURS` (default 72; `0` turns it off).** | A stop on Friday afternoon is made up on Monday morning; anything older is history. |
| **More than 6 hours late: proposed for a person, never auto-approved,** whatever `PM_AUTO_APPROVE` says. | An end-of-day summary posted on its own the next day is news about a day that is over. |
| **A run is recorded only if it did its work.** A crash, a morning brief that was not generated, an end-of-day summary whose model failed, an evening channel brief before P1 wrote its record, a weekly report that could not be made: each is tried again at the next start. | Otherwise one bad run would be remembered as a good one. |
| **A job is made up only if it can be told which moment to work for** (it takes `moment`), and a late one only if it can be held (it takes a `policy`, or it never sends, as the weekly report). | The alternative is a late run that posts itself. |

Idempotency is the second safety: every job keys its proposal by channel and local date (or week ending), so a made-up run that finds the day already proposed makes no second one.

## An evening brief waits for P1's record while the scheduler runs

P1 writes the day's outcome record after its digest. The evening brief is due fifteen minutes after the digest, but if P1 is slow the record is not there yet and the brief
ends as `no_data` (`record_not_written_yet`). Before this, nothing tried again until the next start. Now an evening brief that the clock fires asks again every minute
for up to `PM_EVENING_WAIT_MINUTES` (default 60; `0` turns it off), and makes the brief as soon as the record is there. It is the same job, so the run is recorded once, at the
moment it was scheduled for.

The job that proposes risks and ticket changes from the chat in a tracker-only agent (`PM_TRACKER_ONLY_BATCHES=1`) waits for the record in the same way.

It waits only in that case: not for a record that is missing for another reason (none at all, or one P1 did not clear to pass on), and never when the run is made for a given
moment (a catch-up at start, a full cycle, a hand run), because the record of a day that is over will not change by waiting. When the scheduler is stopped the wait ends at once
and the next start makes the brief up as before. Morning briefs do not wait (they read yesterday's record). A brief with the tracker's part (`--tracker-evening`) does not wait
either. A brief with the tracker's part (`--tracker-evening`) waits in the same way, so that it is not sent without the chat while the chat is still coming.

## The evening brief goes as soon as the record is saved

The brief's own time is the backstop. From the digest time the running scheduler looks each minute and makes the brief as soon as the day's record is there, so it usually
arrives a few minutes early. The scheduled run then finds that proposal and is noted as done. `PM_EVENING_EARLY=0` turns this off.

## A day with nothing to report

With nothing new in the tracker and no work summary, a short note saying so is posted, so that a day is not silently missed. Nothing is posted when the tracker could not be
read (the run fails) or when the note would have to wait for a person, such as a late run made up after a restart (the run is noted as skipped). `PM_QUIET_BRIEF=0` turns the
note off.

## While the scheduler is running: a machine that slept

Catch-up at start covers a scheduler that was stopped. A Mac that sleeps through a fire time and wakes with the process still alive has no start to make anything up at, and
APScheduler drops what it slept through for longer than its six-hour grace. So the scheduler also looks again every `PM_CATCH_UP_TICK_MINUTES` (default 10) with the same plan:
the latest fire time of each job inside the lookback, if no finished run is recorded for it, is made up with `moment=` that time, and under the same rules (a run more than six
hours late is proposed for a person and never posted by itself). Three more rules keep it from doing a run twice or forever:

- a fire time younger than ten minutes is left alone: the scheduler's own late run of it may be starting just now;
- a fire time whose run is under way (the scheduler's own, or one made up and not yet ended) is left alone;
- a fire time is handed over at most three times in all, the start-up make-up counting as the first, so a job that keeps reporting it has nothing to work from is not hammered.

The banner says "Catch-up while running: every 10 minutes ...". Found on 11 Dec 2026: both stewards missed their morning briefs and gap detection because the Mac slept, and made them up only
when they were restarted.

A run APScheduler drops as too late was handed over first, so it has a noted start. The catch-up takes that start back when the scheduler says
the run was missed; until 30 December 2026 it did not, so such a run looked under way and was made up only after a restart.

## Switches

- `--no-catch-up` on the scheduler, or `PM_CATCH_UP_HOURS=0`: off, and nothing is written to the database.
- `PM_CATCH_UP_HOURS=N`: how far back a missed run is made up.
- `PM_CATCH_UP_TICK_MINUTES=N`: how often a running scheduler looks again for a missed run (default 10; `0` off, catch-up at start stays).
- `PM_EVENING_WAIT_MINUTES=N`: how long a scheduled evening brief waits for P1's record (default 60; `0` off).
- `PM_EVENING_EARLY=0`: make the evening brief only at its own time.
- `PM_QUIET_BRIEF=0`: post nothing on a day with nothing to report.
- `--print-schedule` starts nothing and writes nothing.

## Not covered

- **P1's runners** (`live_runner_*`) have their own copy of spine in `P3_Agents` and are not changed. P1's digests are idempotent per channel and day, so a catch-up there would be safe, but it is a change in that repo.
- Data a job reads **as of a past moment**: the tracker's history is reconstructed point-in-time, but P1's channel records are read by day. A made-up channel brief is built from the day's record, whatever the clock says.
- A scheduler that was never started under catch-up has no ledger; see the first rule.
