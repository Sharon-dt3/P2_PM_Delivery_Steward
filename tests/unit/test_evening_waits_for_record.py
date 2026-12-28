"""The scheduled evening brief asks again for P1's record when it is not written yet (DEB step 156), instead of ending as `no_data` and waiting for the next start."""
from __future__ import annotations

import inspect
from datetime import timedelta

import pytest

from pm.jobs.channel_brief_job import (
    NO_DATA,
    PROPOSED_FROM_RECORD,
    RECORD_NOT_WRITTEN_YET,
    ChannelBriefResult,
)
from pm.scheduling import channel_briefs
from pm.scheduling.channel_briefs import evening_wait, run_evening_brief


def result(status: str, code: str = "") -> ChannelBriefResult:
    return ChannelBriefResult("c", "p1-agent-test", "evening", status, "x", record_code=code)


NOT_YET = result(NO_DATA, RECORD_NOT_WRITTEN_YET)
MADE = result(PROPOSED_FROM_RECORD)


class Job:
    """Stands in for the brief job: gives each answer in turn, then the last again, and counts the asks."""

    def __init__(self, *answers: ChannelBriefResult) -> None:
        self.answers, self.asked, self.held = list(answers), 0, []

    def __call__(self, *args, **kwargs) -> ChannelBriefResult:
        self.asked += 1
        self.held.append(kwargs.get("hold_for_record"))
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


class Time:
    """A clock that moves only when the brief sleeps, and a sleep that can say the scheduler is closing."""

    def __init__(self, closing_after: int | None = None) -> None:
        self.now, self.slept, self.closing_after = 0.0, [], closing_after

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> bool:
        self.slept.append(seconds)
        self.now += seconds
        return self.closing_after is not None and len(self.slept) >= self.closing_after


@pytest.fixture
def job(monkeypatch: pytest.MonkeyPatch):
    def _use(*answers: ChannelBriefResult) -> Job:
        made = Job(*answers)
        monkeypatch.setattr(channel_briefs, "run_channel_brief_job", made)
        return made

    return _use


def run(clock: Time, *, wait: timedelta | None = timedelta(minutes=60), **kwargs) -> ChannelBriefResult:
    return run_evening_brief(wait=wait, every=300, sleep=clock.sleep, clock=clock.clock, **kwargs)


def test_it_asks_again_until_p1s_record_is_there_and_then_returns_the_brief(job) -> None:
    made = job(NOT_YET, NOT_YET, MADE)
    clock = Time()

    assert run(clock) is MADE
    assert (made.asked, clock.slept) == (3, [300, 300])


def test_it_gives_up_when_the_wait_is_over_and_returns_what_it_last_found(job) -> None:
    made = job(NOT_YET)
    clock = Time()

    assert run(clock, wait=timedelta(minutes=15)).status == NO_DATA
    assert (made.asked, clock.slept) == (4, [300, 300, 300])  # the first ask, then one every five minutes until fifteen have passed


def test_the_brief_is_held_back_until_the_wait_is_over_and_then_goes_with_what_there_is(job) -> None:
    made = job(NOT_YET, NOT_YET, NOT_YET, MADE)

    assert run(Time(), wait=timedelta(minutes=15)) is MADE
    assert made.held == [True, True, True, False]


@pytest.mark.parametrize("code", ["no_record", "record_refused", ""])
def test_a_brief_with_nothing_for_another_reason_does_not_wait(job, code: str) -> None:
    made = job(result(NO_DATA, code))
    clock = Time()

    run(clock)

    assert (made.asked, clock.slept) == (1, [])


def test_a_brief_that_was_made_does_not_wait(job) -> None:
    made = job(MADE)
    clock = Time()

    run(clock)

    assert (made.asked, clock.slept) == (1, [])


def test_a_run_for_a_given_moment_never_waits_because_the_day_is_over(job) -> None:
    made = job(NOT_YET)
    clock = Time()

    run(clock, moment=object())

    assert (made.asked, clock.slept) == (1, [])
    assert made.held == [None]  # nothing is held back: what there is goes out


def test_waiting_turned_off_does_not_wait(job, monkeypatch: pytest.MonkeyPatch) -> None:
    made = job(NOT_YET)
    clock = Time()
    monkeypatch.setenv("PM_EVENING_WAIT_MINUTES", "0")

    run(clock, wait=None)

    assert (made.asked, clock.slept) == (1, [])


def test_the_scheduler_closing_ends_the_wait_at_once(job) -> None:
    made = job(NOT_YET)
    clock = Time(closing_after=1)

    ended = run(clock)

    assert ended.status == NO_DATA and ended.not_done_reason.startswith("stopped while waiting") and ended.skip_reason == ""
    assert (made.asked, len(clock.slept)) == (1, 1)


def test_the_wait_comes_from_the_environment_and_a_bad_value_says_what_is_wrong(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PM_EVENING_WAIT_MINUTES", raising=False)
    assert evening_wait() == timedelta(minutes=60)
    monkeypatch.setenv("PM_EVENING_WAIT_MINUTES", "20")
    assert evening_wait() == timedelta(minutes=20)
    monkeypatch.setenv("PM_EVENING_WAIT_MINUTES", "0")
    assert evening_wait() is None
    for bad in ("soon", "-5"):
        monkeypatch.setenv("PM_EVENING_WAIT_MINUTES", bad)
        with pytest.raises(ValueError, match="PM_EVENING_WAIT_MINUTES"):
            evening_wait()


def test_only_the_evening_job_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []
    monkeypatch.setattr(channel_briefs, "add_scheduled_jobs", lambda scheduler, entries, *, to_spec, job_fn, job_kwargs: seen.append(job_fn))

    channel_briefs.add_brief_jobs(object(), [], "evening")
    channel_briefs.add_brief_jobs(object(), [], "morning")

    assert seen == [run_evening_brief, channel_briefs.run_channel_brief_job]


def test_catch_up_and_the_full_cycle_still_see_the_moment_and_the_policy_the_job_takes() -> None:
    params = inspect.signature(run_evening_brief).parameters

    assert "moment" in params
    assert "policy" in params
