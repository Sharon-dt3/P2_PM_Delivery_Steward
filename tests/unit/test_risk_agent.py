"""The observe-only risk follow-up agent: what it asks, what it keeps after the checks in code, when it looks again, and that it cannot reach anyone."""

from __future__ import annotations

import ast
import json
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest
from apscheduler.schedulers.background import BackgroundScheduler
from spine.llm.gateway import LLMResponse

from pm.adapters.risk_log import Risk
from pm.adapters.tracker import ItemComment, TrackerItem, TransitionRecord
from pm.jobs import risk_agent_job as job
from pm.risk_agent import agent
from pm.risk_agent.judgement import ESCALATE_AFTER_QUIET_HOURS, NUDGE_AFTER_QUIET_HOURS
from pm.risk_agent.store import JudgementStore
from pm.scheduling import risk_agent as schedule
from pm.scheduling.config import ProjectScheduleConfig

NOW = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)
ON = {"PM_RISK_AGENT": "1"}
RISK_TITLE = "Payments sandbox keeps timing out"
QUOTE = "Payments sandbox keeps timing out"
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class Gateway:
    """Stands in for the model: canned answers in order, and every prompt it was asked."""

    def __init__(self, *answers: dict | Exception) -> None:
        self._answers = list(answers)
        self.prompts: list[str] = []

    def generate(self, prompt, **kwargs):
        self.prompts.append(prompt)
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return LLMResponse(text=json.dumps(answer), provider="x", model="fake", prompt_tokens=100, completion_tokens=20, latency_ms=0.0, cache_hit=False)


class Log:
    def __init__(self, *risks: Risk) -> None:
        self.risks = list(risks)

    def list_risks(self) -> list[Risk]:
        return self.risks


class Tracker:
    """One item per id, quiet for `quiet_hours` (its last move), with optional comments."""

    def __init__(self, quiet_hours: float, assignee: str | None = "amy", comments: list[ItemComment] | None = None, broken: bool = False) -> None:
        self.quiet_hours, self.assignee, self.comments, self.broken = quiet_hours, assignee, comments or [], broken

    def get_item(self, item_id: str) -> TrackerItem:
        if self.broken:
            raise OSError("tracker down")
        return TrackerItem(id=item_id, title="T", status="blocked", sprint_id="s", assignee_id=self.assignee, created_at="2026-12-01")

    def list_transitions(self, item_id: str) -> list[TransitionRecord]:
        at = (NOW - timedelta(hours=self.quiet_hours)).isoformat()
        return [TransitionRecord(item_id=item_id, from_status="in_progress", to_status="blocked", changed_at=at)]

    def list_comments(self, item_id: str) -> list[ItemComment]:
        return self.comments


def risk(risk_id="RISK-1", status="open", item="ITEM-1", opened="2026-12-01") -> Risk:
    return Risk(id=risk_id, title=RISK_TITLE, description="The sandbox answers slowly.", severity="high", status=status, related_item_id=item, opened_at=opened)


def answer(about="RISK-1", **overrides) -> dict:
    base = {
        "status": "open", "action": "nudge", "who": "amy", "urgency": "normal", "wording": "Hi {person}, could you update us on the sandbox?",
        "evidence": [{"fact_id": f"risk:{about}", "quote": QUOTE}], "confidence": 0.8, "why": "Quiet for days.",
    }
    return {**base, **overrides}


@pytest.fixture()
def db(tmp_path) -> Path:
    path = tmp_path / "pm.db"
    JudgementStore(path)  # brings the schema up to date
    return path


def run(db, gateway, tracker, *risks, lead="lead", env=ON, now=NOW):
    return agent.run_risk_agent(gateway=gateway, risk_log=Log(*risks), tracker=tracker, lead_id=lead, db_path=db, now=now, env=env)


def stored(db) -> list[tuple]:
    import sqlite3

    conn = sqlite3.connect(db)
    try:
        return conn.execute("SELECT risk_id, status, action, who_person_id, note FROM risk_judgements ORDER BY id").fetchall()
    finally:
        conn.close()


# --- off unless set ------------------------------------------------------------------------------------------------------------------------


def test_it_does_nothing_unless_switched_on(db):
    gateway = Gateway()
    assert run(db, gateway, Tracker(100), risk(), env={}) == []
    assert gateway.prompts == []


# --- the checks in code ----------------------------------------------------------------------------------------------------------------------


def test_a_nudge_stands_when_the_item_has_been_quiet_and_the_evidence_checks_out(db):
    [judgement] = run(db, Gateway(answer()), Tracker(NUDGE_AFTER_QUIET_HOURS + 5), risk())
    assert (judgement.action, judgement.who) == ("nudge", "amy")
    assert stored(db) == [("RISK-1", "open", "nudge", "amy", "")]


def test_a_nudge_is_held_back_when_the_item_was_active_a_few_hours_ago(db):
    [judgement] = run(db, Gateway(answer()), Tracker(3), risk())
    assert judgement.action == "wait" and judgement.who is None and judgement.wording == ""
    assert "active too recently" in judgement.note


def test_invented_evidence_means_wait(db):
    bad = answer(evidence=[{"fact_id": "risk:RISK-1", "quote": "this was never said anywhere"}, {"fact_id": "risk:RISK-9", "quote": QUOTE}])
    [judgement] = run(db, Gateway(bad), Tracker(100), risk())
    assert judgement.action == "wait" and "no evidence" in judgement.note


def test_a_short_quote_is_not_evidence(db):
    [judgement] = run(db, Gateway(answer(evidence=[{"fact_id": "risk:RISK-1", "quote": "Payments"}])), Tracker(100), risk())
    assert judgement.action == "wait"


def test_low_confidence_means_wait(db):
    [judgement] = run(db, Gateway(answer(confidence=0.3)), Tracker(100), risk())
    assert judgement.action == "wait" and "not sure enough" in judgement.note


def test_a_nudge_needs_an_assignee_and_goes_to_that_person_whatever_the_model_names(db):
    [none] = run(db, Gateway(answer()), Tracker(100, assignee=None), risk())
    assert none.action == "wait" and "no assignee" in none.note
    [named] = run(db, Gateway(answer("RISK-2", who="someone-else")), Tracker(100), risk("RISK-2"))
    assert named.who == "amy"


def test_an_escalation_goes_to_the_lead_and_needs_a_longer_quiet(db):
    [soon] = run(db, Gateway(answer(action="escalate")), Tracker(NUDGE_AFTER_QUIET_HOURS + 5), risk())
    assert soon.action == "wait" and "too recently to escalate" in soon.note
    [late] = run(db, Gateway(answer("RISK-2", action="escalate")), Tracker(ESCALATE_AFTER_QUIET_HOURS + 5), risk("RISK-2"))
    assert (late.action, late.who) == ("escalate", "lead")
    [nobody] = run(db, Gateway(answer("RISK-3", action="escalate")), Tracker(200), risk("RISK-3"), lead=None)
    assert nobody.action == "wait" and "no lead" in nobody.note


def test_resolved_needs_a_cited_fact_about_the_item_not_only_the_entry(db):
    only_entry = answer(status="resolved", action="none", wording="")
    [judgement] = run(db, Gateway(only_entry), Tracker(100), risk())
    assert judgement.status == "open" and "cites nothing about the item" in judgement.note
    comment = ItemComment(id=7, item_id="ITEM-1", author_id="amy", body="The sandbox is fixed and the timeouts are gone.", created_at=(NOW - timedelta(hours=2)).isoformat())
    cited = answer(status="resolved", action="none", wording="", evidence=[{"fact_id": "comment:ITEM-1:7", "quote": "The sandbox is fixed and the timeouts are gone."}])
    [done] = run(db, Gateway(cited), Tracker(100, comments=[comment]), risk("RISK-2"))
    assert (done.status, done.action) == ("resolved", "none")


def test_the_wording_is_cut_back_to_a_whole_sentence(db):
    long = "Please tell us how the sandbox is going. " * 30
    [judgement] = run(db, Gateway(answer(wording=long)), Tracker(100), risk())
    assert len(judgement.wording) <= 600 and judgement.wording.endswith(".")


# --- what is looked at, and when -----------------------------------------------------------------------------------------------------------------


def test_only_open_risks_are_looked_at(db):
    gateway = Gateway(answer())
    run(db, gateway, Tracker(100), risk("RISK-1", status="closed"), risk("RISK-2", status="mitigated"), risk("RISK-3"))
    assert len(gateway.prompts) == 1 and "RISK-3" in gateway.prompts[0]


def test_it_looks_again_only_when_the_facts_change_or_a_day_has_passed(db):
    tracker = Tracker(100)
    run(db, Gateway(answer()), tracker, risk())
    again = Gateway(answer())
    assert run(db, again, tracker, risk(), now=NOW + timedelta(hours=1)) == [] and again.prompts == []
    assert len(run(db, Gateway(answer()), tracker, risk(), now=NOW + timedelta(hours=agent.RELOOK_HOURS + 1))) == 1
    comment = ItemComment(id=9, item_id="ITEM-1", author_id="amy", body="Still waiting on the vendor.", created_at=(NOW + timedelta(hours=2)).isoformat())
    assert len(run(db, Gateway(answer()), Tracker(100, comments=[comment]), risk(), now=NOW + timedelta(hours=2))) == 1


def test_a_resolved_risk_is_not_looked_at_again_for_time_alone(db):
    resolved = answer(status="not_a_risk", action="none", wording="", evidence=[])
    run(db, Gateway(resolved), Tracker(100), risk())
    assert run(db, Gateway(), Tracker(100), risk(), now=NOW + timedelta(days=3)) == []


def test_the_daily_cap_holds(db):
    env = {**ON, "PM_RISK_AGENT_CALLS_A_DAY": "2"}
    gateway = Gateway(answer(), answer(), answer())
    done = run(db, gateway, Tracker(100), risk("R1"), risk("R2"), risk("R3"), env=env)
    assert len(done) == 2 and len(gateway.prompts) == 2
    assert run(db, Gateway(), Tracker(100), risk("R3"), env=env) == []


def test_a_model_that_fails_is_logged_and_the_pass_does_not_raise(db):
    gateway = Gateway(RuntimeError("model down"), RuntimeError("model down"), answer())
    assert run(db, gateway, Tracker(100), risk("R1"), risk("R2"), risk("R3")) == []  # gives up after two failures
    assert stored(db) == []


def test_a_risk_whose_item_cannot_be_read_is_left_for_the_next_pass(db):
    gateway = Gateway()
    assert run(db, gateway, Tracker(100, broken=True), risk()) == [] and gateway.prompts == []


# --- what the model is shown ---------------------------------------------------------------------------------------------------------------------


def test_the_prompt_carries_people_as_ids_the_computed_quiet_and_the_observing_line(db):
    gateway = Gateway(answer())
    run(db, gateway, Tracker(100), risk())
    prompt = gateway.prompts[0]
    assert "- amy (the item's assignee)" in prompt and "- lead (the lead)" in prompt
    assert "quiet for 100.0 hours" in prompt and "has been open for 20.4 days" in prompt
    assert "Nothing you decide is sent to anyone" in prompt and "{" not in prompt.replace("{person}", "")


def test_the_acting_line_is_used_only_when_sends_are_switched_on(db):
    gateway = Gateway(answer())
    run(db, gateway, Tracker(100), risk(), env={**ON, "PM_RISK_AGENT_SENDS": "1"})
    assert "may be sent to the person" in gateway.prompts[0]


# --- it cannot reach anyone ----------------------------------------------------------------------------------------------------------------


def test_the_agent_modules_import_nothing_that_can_send_or_propose():
    forbidden = ("approval", "teams", "publisher", "write_guard", "proposals", "followup", "guarded_send")
    for name in ("agent", "judgement", "situation", "store"):
        tree = ast.parse((Path(agent.__file__).parent / f"{name}.py").read_text())
        modules = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)] + [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        assert not [m for m in modules if any(word in m.lower() for word in forbidden)], (name, modules)


# --- the job and when it runs ----------------------------------------------------------------------------------------------------------------


def config(**changes) -> ProjectScheduleConfig:
    base = {"channel_id": "19:real@thread.tacv2", "timezone": "Asia/Colombo", "working_days": DAYS, "morning_brief_time": time(8, 0), "end_of_day_time": time(17, 0)}
    return ProjectScheduleConfig(**{**base, **changes})


def test_the_job_is_off_unless_switched_on(monkeypatch, db):
    monkeypatch.delenv("PM_RISK_AGENT", raising=False)
    assert job.run_risk_agent_job(config(), moment=NOW, db_path=db)[0] == job.SKIPPED_OFF


def test_the_job_skips_a_non_working_day(monkeypatch, db):
    monkeypatch.setenv("PM_RISK_AGENT", "1")
    saturday = datetime(2026, 12, 19, 10, 0, tzinfo=timezone.utc)
    assert job.run_risk_agent_job(config(working_days=["Mon", "Tue", "Wed", "Thu", "Fri"]), moment=saturday, db_path=db)[0] == job.SKIPPED_NON_WORKING_DAY


def test_the_job_never_raises_and_says_when_it_failed(monkeypatch, db):
    monkeypatch.setenv("PM_RISK_AGENT", "1")
    monkeypatch.setattr(job, "follow_the_log", lambda *_: (_ for _ in ()).throw(RuntimeError("boom")))
    status, detail = job.run_risk_agent_job(config(), moment=NOW, db_path=db)
    assert status == job.FAILED and "boom" in detail


def test_it_is_scheduled_after_the_gap_detector_on_the_first_channels_calendar(db):
    scheduler = BackgroundScheduler()
    cfg = config()
    assert schedule.add_risk_agent_job(scheduler, [(cfg, "c1")], db_path=db) is cfg
    assert scheduler.get_job(schedule.JOB_ID) is not None
    assert schedule.run_time(cfg) == time(8, 25)
    assert schedule.add_risk_agent_job(BackgroundScheduler(), [], db_path=db) is None
