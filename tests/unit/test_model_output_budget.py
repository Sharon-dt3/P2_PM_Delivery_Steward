"""A section with many facts must not be cut off by the model's output limit: a cut-off answer comes back as `{}` and the section is shown as recorded."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from spine.llm.gateway import LLMResponse
from spine.prompts.registry import PromptRegistry

from pm.reporting import end_of_day_summary, morning_brief, weekly_narrative
from pm.reporting.output_budget import DEFAULT_TOKENS, TOKENS_MAX, tokens_for


class Spy:
    def __init__(self):
        self.limits = []

    def generate(self, prompt, **kwargs):
        self.limits.append(kwargs.get("max_tokens"))
        return LLMResponse(text='{"lines": []}', provider="f", model="f", prompt_tokens=0, completion_tokens=0, latency_ms=0.0, cache_hit=False)


def test_a_small_section_keeps_the_default_limit():
    assert tokens_for(0) == DEFAULT_TOKENS and tokens_for(2) == DEFAULT_TOKENS


def test_the_limit_grows_with_the_facts_and_never_shrinks_as_they_grow():
    sizes = [tokens_for(n) for n in range(0, 60)]
    assert sizes == sorted(sizes)
    assert tokens_for(5) > DEFAULT_TOKENS and tokens_for(20) > tokens_for(5)


def test_the_limit_has_a_ceiling():
    assert tokens_for(10_000) == TOKENS_MAX


def test_a_section_of_seven_lines_is_given_room_for_seven_lines():
    assert tokens_for(7) >= 7 * 150  # a line is measured at 75 to 150 tokens


def test_the_morning_brief_asks_for_room_in_proportion_to_the_facts():
    spy = Spy()
    items = [morning_brief._FactLine(reference_id=f"item:RSA-{n}", detail=f"RSA-{n} is blocked.") for n in range(1, 13)]
    prompt = PromptRegistry().get(morning_brief.MORNING_BRIEF_CAPABILITY)

    morning_brief._generate_section_lines(spy, prompt, "blockers", items)

    assert spy.limits and set(spy.limits) == {tokens_for(12)}


def test_the_end_of_day_summary_asks_for_room_in_proportion_to_the_facts():
    spy = Spy()
    items = [SimpleNamespace(item_id=f"RSA-{n}", detail=f"RSA-{n} moved from To Do to Done.") for n in range(1, 13)]
    facts = SimpleNamespace(sections={end_of_day_summary.SHIPPED: items})
    prompt = PromptRegistry().get(end_of_day_summary.SUMMARY_CAPABILITY)

    end_of_day_summary._section_lines(spy, prompt, facts, end_of_day_summary.SHIPPED)

    assert spy.limits and set(spy.limits) == {tokens_for(12)}


def test_the_weekly_narrative_asks_for_room_in_proportion_to_the_facts():
    spy = Spy()
    items = [weekly_narrative.FactLine(reference_id=f"item:RSA-{n}", detail=f"RSA-{n} is blocked.") for n in range(1, 13)]
    prompt = PromptRegistry().get(weekly_narrative.NARRATIVE_CAPABILITY)

    weekly_narrative._generate_lines(spy, prompt, items)

    assert spy.limits and set(spy.limits) == {tokens_for(12)}
