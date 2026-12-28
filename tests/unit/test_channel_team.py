"""A project whose channel is in another team sends that team with its posts, and one that names none sends none."""

from __future__ import annotations

import json

import httpx

from pm.adapters.teams import get_teams_publisher

TEAM = "11111111-2222-3333-4444-555555555555"


def sent_by(monkeypatch, **team) -> dict:
    sent = []
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "power_automate")
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", "https://flow.example.test/post")
    publisher = get_teams_publisher(**team)
    publisher._client = httpx.Client(transport=httpx.MockTransport(lambda request: sent.append(json.loads(request.content)) or httpx.Response(202)))
    publisher.post_channel_message("19:one", "hello")
    return sent[0]


def test_the_team_set_for_a_project_goes_with_its_posts(monkeypatch):
    monkeypatch.setenv("PM_TEAMS_TEAM_ID", TEAM)

    assert sent_by(monkeypatch)["team_id"] == TEAM


def test_a_team_given_for_a_test_message_goes_with_it(monkeypatch):
    monkeypatch.delenv("PM_TEAMS_TEAM_ID", raising=False)

    assert sent_by(monkeypatch, team_id=TEAM)["team_id"] == TEAM


def test_with_no_team_none_is_sent(monkeypatch):
    monkeypatch.delenv("PM_TEAMS_TEAM_ID", raising=False)

    assert "team_id" not in sent_by(monkeypatch)
