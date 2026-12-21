"""One pass of the observe-only risk follow-up agent.

For each open entry in the risk log that is due a look, it builds the situation, asks the model one question, checks the answer in code and writes
down what it would do. An entry is looked at again when what the model would be shown has changed, or after RELOOK_HOURS when it was still open (time
passing changes the right action). It spends at most PER_RUN model calls in a pass and a day's cap in all (PM_RISK_AGENT_CALLS_A_DAY).
It never messages anyone: this module takes no publisher and imports none.
"""

from __future__ import annotations

import hashlib
import logging
import os
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path

from spine.llm.structured import generate_structured
from spine.prompts.registry import PromptRegistry

from pm.adapters.risk_log import RiskLogStore
from pm.adapters.tracker import Tracker
from pm.risk_agent.judgement import Judgement, RiskJudgementDraft, check
from pm.risk_agent.situation import Situation, open_risks, situation_for
from pm.risk_agent.store import Costs, JudgementStore, LastLook
from pm.state.moments import parse_moment

logger = logging.getLogger(__name__)

CAPABILITY = "pm32_risk_follow_up"
OBSERVING = "pm32_risk_follow_up_observing"
ACTING = "pm32_risk_follow_up_acting"
"""What the model is told its words will come to: two short prompts of their own, in prompts/."""
ENV_SWITCH = "PM_RISK_AGENT"
ENV_SENDS = "PM_RISK_AGENT_SENDS"
ENV_DAILY_CAP = "PM_RISK_AGENT_CALLS_A_DAY"
DEFAULT_DAILY_CAP = 30
PER_RUN = 10
RELOOK_HOURS = 24.0
ANSWER_TOKENS = 1500
GIVE_UP_AFTER_FAILURES = 2


def enabled(env: Mapping[str, str] | None = None) -> bool:
    """On only when set to exactly 1: it spends model calls, so it is off until someone says so."""
    return (os.environ if env is None else env).get(ENV_SWITCH, "") == "1"


def sends_enabled(env: Mapping[str, str] | None = None) -> bool:
    """Whether the agent is told its words may be sent. Nothing in this module sends: it only changes what the model is told."""
    source = os.environ if env is None else env
    return source.get(ENV_SENDS, "") == "1" and enabled(source)


def daily_cap(env: Mapping[str, str] | None = None) -> int:
    raw = (os.environ if env is None else env).get(ENV_DAILY_CAP, "").strip()
    try:
        return max(0, int(raw)) if raw else DEFAULT_DAILY_CAP
    except ValueError:
        return DEFAULT_DAILY_CAP


def fingerprint(situation: Situation) -> str:
    """What the model would be shown, in one short string: a change in it is a reason to look again."""
    text = "\n".join(f"{fact.id}|{fact.text}" for fact in situation.facts)
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def due_for_look(last: LastLook | None, seen: str, now: datetime) -> bool:
    if last is None or last.seen != seen:
        return True
    return last.status == "open" and now - parse_moment(last.judged_at).astimezone(timezone.utc) >= timedelta(hours=RELOOK_HOURS)


class _Counting:
    """The gateway, remembering what the calls for one risk cost."""

    def __init__(self, gateway) -> None:
        self._gateway = gateway
        self.model, self.prompt_tokens, self.completion_tokens, self.cache_hit = "", 0, 0, True

    def generate(self, *args, **kwargs):
        response = self._gateway.generate(*args, **kwargs)
        self.model = response.model
        self.prompt_tokens += response.prompt_tokens
        self.completion_tokens += response.completion_tokens
        self.cache_hit = self.cache_hit and response.cache_hit
        return response


def _people_block(situation: Situation) -> str:
    return "\n".join(f"- {person} ({role})" for person, role in sorted(situation.people.items())) or "- (none known)"


def _facts_block(situation: Situation) -> str:
    return "\n".join(f"- {fact.id} | {fact.at.isoformat() if fact.at else 'undated'} | {fact.text}" for fact in situation.facts)


def _quiet(situation: Situation) -> str:
    return "an unknown time (no history on the item)" if situation.quiet_hours is None else f"{situation.quiet_hours} hours"


def _prompt(registry: PromptRegistry, situation: Situation, now: datetime, env: Mapping[str, str] | None = None):
    template = registry.get(CAPABILITY)
    return template, template.render(
        consequence=registry.get(ACTING if sends_enabled(env) else OBSERVING).render().strip(), now=now.isoformat(),
        age_days=situation.age_days, quiet=_quiet(situation), people_block=_people_block(situation), facts_block=_facts_block(situation),
    )


def _look(
    situation: Situation, seen: str, gateway, registry: PromptRegistry, store: JudgementStore, now: datetime,
    env: Mapping[str, str] | None = None,
) -> Judgement:
    template, prompt = _prompt(registry, situation, now, env)
    counting = _Counting(gateway)
    draft = generate_structured(counting, prompt, RiskJudgementDraft, tool_name="risk_judgement", max_tokens=ANSWER_TOKENS)
    judgement = check(draft, situation)
    store.record(
        judgement, now=now, seen=seen,
        costs=Costs(counting.model, template.version, counting.prompt_tokens, counting.completion_tokens, counting.cache_hit),
    )
    return judgement


def run_risk_agent(
    *,
    gateway,
    risk_log: RiskLogStore,
    tracker: Tracker,
    lead_id: str | None,
    db_path: str | Path,
    now: datetime | None = None,
    registry: PromptRegistry | None = None,
    env: Mapping[str, str] | None = None,
) -> list[Judgement]:
    """The judgements written in this pass. Never raises: a risk that cannot be judged is logged and left for the next pass."""
    if not enabled(env):
        return []
    now = now or datetime.now(timezone.utc)
    registry, store = registry or PromptRegistry(), JudgementStore(db_path)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    allowed = min(PER_RUN, daily_cap(env) - store.looks_since(day_start))
    done: list[Judgement] = []
    failures = 0
    try:
        candidates = []
        for risk in open_risks(risk_log.list_risks()):
            try:
                situation = situation_for(risk, tracker, lead_id, now)
            except Exception as exc:  # noqa: BLE001 - a risk whose item cannot be read is left for the next pass
                logger.warning("risk agent could not read the situation for %s: %s: %s", risk.id, type(exc).__name__, exc)
                continue
            seen, last = fingerprint(situation), store.last_look(risk.id)
            if due_for_look(last, seen, now):
                candidates.append((last is not None, last.judged_at if last else "", seen, situation))
        candidates.sort(key=lambda item: (item[0], item[1]))  # never looked at first, then the longest unlooked
        for _seen_before, _when, seen, situation in candidates:
            if len(done) >= allowed or failures >= GIVE_UP_AFTER_FAILURES:
                break
            try:
                done.append(_look(situation, seen, gateway, registry, store, now, env))
            except Exception as exc:  # noqa: BLE001 - one risk must not stop the others, or the scheduler
                failures += 1
                logger.warning("risk agent could not judge %s: %s: %s", situation.risk.id, type(exc).__name__, exc)
    except Exception as exc:  # noqa: BLE001 - the agent is an observer: it must never cost the scheduler a tick
        logger.warning("risk agent pass failed: %s: %s", type(exc).__name__, exc)
    return done
