"""DEB tells each agent it starts its own name in DEB_AGENT_NAME. Every model call the agent logs
then says who made it, so agents that share one call log (P1's two runners and the Jira worklog)
can be told apart by DEB's statistics page (DEB PL-08, ADR-035). An agent started by hand has no
name, and its lines are as they were."""

import json

import pytest
from spine.llm.gateway import LLMGateway


@pytest.fixture
def calls(tmp_path, monkeypatch):
    def fake_call_provider(self, provider, prompt, system, max_tokens, temperature, tools, tool_choice):
        return "fake response", "fake-model", 10, 5

    monkeypatch.setattr(LLMGateway, "_call_provider", fake_call_provider)
    monkeypatch.delenv("DEB_AGENT_NAME", raising=False)
    path = tmp_path / "calls.jsonl"

    def make_and_call():
        gateway = LLMGateway(
            provider="anthropic",
            anthropic_api_key="test-key",
            cache_dir=tmp_path / "cache",
            call_log_path=path,
        )
        gateway.generate("What is the status of channel X?")
        gateway.generate("What is the status of channel X?")  # the second is a cache hit
        return [json.loads(line) for line in path.read_text().splitlines()]

    return make_and_call


def test_each_call_line_carries_the_agents_name_when_deb_told_it(calls, monkeypatch):
    monkeypatch.setenv("DEB_AGENT_NAME", "p1-agent-test")

    lines = calls()

    assert [line["agent"] for line in lines] == ["p1-agent-test", "p1-agent-test"]
    assert [line["cache_hit"] for line in lines] == [False, True]  # cache hits are named too


def test_an_agent_started_by_hand_writes_no_name(calls):
    lines = calls()

    assert len(lines) == 2
    assert all("agent" not in line for line in lines)


def test_a_blank_name_is_no_name(calls, monkeypatch):
    monkeypatch.setenv("DEB_AGENT_NAME", "   ")

    assert all("agent" not in line for line in calls())


def test_the_rest_of_the_line_is_as_it_was(calls, monkeypatch):
    monkeypatch.setenv("DEB_AGENT_NAME", "jira-worklog-summary")

    [first, _] = calls()

    assert set(first) == {
        "timestamp", "cache_key", "provider", "model", "prompt_tokens", "completion_tokens",
        "latency_ms", "cache_hit", "degraded", "agent",
    }  # fmt: skip
