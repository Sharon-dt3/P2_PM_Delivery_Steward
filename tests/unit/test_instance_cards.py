"""One card service, every project: each project's cards go to its own approvers, and a press is decided with that project's settings.

Everything is in temporary folders. Nothing is started but the one short process a button press runs, on stand-in settings, and nothing can reach Teams.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from spine.approval.proposals import ProposalStore

from pm.api import copilot_studio_api as api
from pm.api.instance_cards import (
    INSTANCES_ENV_VAR,
    InstanceCardError,
    InstanceCards,
    addressed,
    approver_list,
)
from pm.instance import prepare_data

KEY = "test-key"


def project(root: Path, name: str, approvers: str, title: str) -> Path:
    """An instance folder with its database, and one risk-log entry waiting for a decision."""
    folder = root / name
    folder.mkdir(parents=True)
    (folder / ".env").write_text(
        f"BASE_SETTINGS=../../main.env\nPM_TRACKER=jira\nPM_JIRA_PROJECTS={title}\nPM_APPROVER_IDS={approvers}\nPM_PROJECT_NAME={title}\n"
    )
    prepare_data(folder, "data/risk_log.csv")
    return folder


def waiting(folder: Path, proposal_type: str = "risk_log_entry") -> str:
    item = f"{folder.name.rsplit('-', 1)[-1].upper()}-1"  # a tracker item's key, which the risk log insists on
    payload = {
        "item_id": item, "title": "Blocked item", "description": "It is blocked.", "impact": "It is late.",
        "mitigation": "Ask.", "owner": None, "local_date": "2026-12-27",
    }
    return ProposalStore(folder / "data" / "pm.db").create(
        type=proposal_type, payload=payload, original_model_output=payload, source_refs=[f"item:{item}"],
        idempotency_key=f"{folder.name}:{proposal_type}",
    ).id


@pytest.fixture()
def root(tmp_path, monkeypatch):
    """A main settings file with no sign-in in it, and a folder of projects beside it."""
    monkeypatch.setattr(os, "environ", dict(os.environ))
    (tmp_path / "main.env").write_text("PM_APPROVER_IDS=lead@example.test\nTEAMS_PUBLISHER_MODE=mock\n")
    for name in ("PM_APPROVER_IDS", "PM_PEER_CARD_SERVICES", "DEB_KILL_SWITCH_FILE"):
        os.environ.pop(name, None)
    return tmp_path / "instances"


def test_each_projects_card_names_the_project_and_goes_to_its_own_approvers(root):
    waiting(project(root, "pm-jira-abc", "ann@example.test", "Abc"))
    waiting(project(root, "pm-jira-xyz", "ben@example.test, cat@example.test", "Xyz"))

    found = InstanceCards(root).claim_new()

    assert [(c["project"], c["recipient"]) for c in found] == [
        ("Abc", "ann@example.test"), ("Xyz", "ben@example.test"), ("Xyz", "cat@example.test"),
    ]
    assert found[0]["card"]["body"][0]["text"] == "Project: Abc"
    assert InstanceCards(root).claim_new() == []  # handed out once
    assert len(InstanceCards(root).list_pending()) == 3


def test_a_project_with_no_approver_is_left_alone_and_nothing_is_marked(root):
    folder = project(root, "pm-jira-abc", "", "Abc")
    waiting(folder)

    assert InstanceCards(root).claim_new() == []

    (folder / ".env").write_text("PM_APPROVER_IDS=ann@example.test\n")
    assert [c["recipient"] for c in InstanceCards(root).claim_new()] == ["ann@example.test"]


def test_a_new_project_is_found_without_a_restart_and_a_broken_one_costs_the_others_nothing(root):
    cards = InstanceCards(root)
    assert cards.claim_new() == []
    broken = project(root, "pm-jira-aaa", "ann@example.test", "Aaa")
    (broken / "data" / "pm.db").write_text("not a database")
    waiting(project(root, "pm-jira-abc", "ann@example.test", "Abc"))

    assert [c["project"] for c in cards.claim_new()] == ["Abc"]


def test_no_folder_named_means_no_projects(root):
    assert InstanceCards.from_env({}).claim_new() == []
    assert InstanceCards.from_env({INSTANCES_ENV_VAR: str(root / "nowhere")}).claim_new() == []


def test_addresses_are_read_once_each_and_a_card_that_names_one_keeps_it():
    assert approver_list(" a@x.test, b@x.test,a@x.test ,") == ("a@x.test", "b@x.test")
    assert addressed([{"id": 1}], ()) == [{"id": 1}]
    assert addressed([{"id": 1, "recipient": "c@x.test"}], ("a@x.test",)) == [{"id": 1, "recipient": "c@x.test"}]


def test_a_press_goes_to_the_project_that_holds_it_and_one_that_does_not_answer_is_refused(root):
    folder = project(root, "pm-jira-abc", "ann@example.test", "Abc")
    held = waiting(folder)
    asked: list[tuple] = []

    def run(where: Path, command: str, sent: dict) -> dict:
        asked.append((where.name, command, sent["user"]))
        raise InstanceCardError("TimeoutExpired")

    cards = InstanceCards(root, run)

    assert cards.card_action({"action": "approve", "proposal_id": "unknown"}, "ann@example.test") is None
    assert cards.card_action({"action": "approve", "proposal_id": held}, "ann@example.test")["outcome"] == "refused"
    assert asked == [("pm-jira-abc", "action", "ann@example.test")]


def test_a_press_is_checked_against_that_projects_approvers_and_nobody_elses(root):
    """The real process, on the stand-in settings: only a rejection, which writes to the project's own database and nowhere else."""
    folder = project(root, "pm-jira-abc", "ann@example.test", "Abc")
    held = waiting(folder)
    store = ProposalStore(folder / "data" / "pm.db")
    cards = InstanceCards(root)

    refused = cards.card_action({"action": "reject", "proposal_id": held}, "lead@example.test")

    assert refused["outcome"] == "refused" and store.get(held).status == "pending"

    done = cards.card_action({"action": "reject", "proposal_id": held}, "ann@example.test")

    assert done["outcome"] == "rejected" and store.get(held).status == "rejected"
    assert cards.decision_card(held)["card"]["type"] == "AdaptiveCard"


def test_the_service_answers_for_the_projects_and_says_who_its_own_cards_go_to(root, tmp_path, monkeypatch):
    held = waiting(project(root, "pm-jira-abc", "ann@example.test", "Abc"))
    main = project(tmp_path / "main", "own", "lead@example.test", "Main")
    own = waiting(main)
    for name, value in {
        "PM_DB_PATH": str(main / "data" / "pm.db"), "PM_APPROVER_IDS": "lead@example.test",
        "PM_COPILOT_API_KEY": KEY, INSTANCES_ENV_VAR: str(root),
    }.items():
        monkeypatch.setitem(os.environ, name, value)

    with TestClient(api.app) as client:
        found = client.post("/claim_new_approvals", headers={"X-API-Key": KEY}).json()["approvals"]
        decision = client.post("/get_decision_card", json={"proposal_id": held}, headers={"X-API-Key": KEY})

    assert [(c["proposal_id"], c["recipient"]) for c in found] == [(own, "lead@example.test"), (held, "ann@example.test")]
    assert decision.status_code == 200


def test_an_approval_writes_to_that_projects_risk_log_and_no_other(root):
    first = project(root, "pm-jira-abc", "ann@example.test", "Abc")
    second = project(root, "pm-jira-xyz", "ann@example.test", "Xyz")
    held = waiting(second)
    settings = second / ".env"
    settings.write_text(settings.read_text().replace("PM_TRACKER=jira", "PM_TRACKER=mock"))  # the stand-in has no Jira sign-in
    empty = (first / "data" / "risk_log.csv").read_text()

    done = InstanceCards(root).card_action({"action": "approve", "proposal_id": held, "severity": "high"}, "ann@example.test")

    assert done["outcome"] == "applied", done
    log = (second / "data" / "risk_log.csv").read_text()
    assert "XYZ-1" in log and "high" in log
    assert (first / "data" / "risk_log.csv").read_text() == empty


def test_a_plain_name_on_the_approver_list_is_never_a_recipient(root):
    waiting(project(root, "pm-jira-abc", "sharon.silva, ann@example.test", "Abc"))
    unaddressed = project(root, "pm-jira-xyz", "sharon.silva", "Xyz")
    waiting(unaddressed)

    assert [c["recipient"] for c in InstanceCards(root).claim_new()] == ["ann@example.test"]
    assert addressed([{"id": 1}], ("lead", "a@x.test")) == [{"id": 1, "recipient": "a@x.test"}]
    (unaddressed / ".env").write_text("PM_APPROVER_IDS=ben@example.test\n")
    assert [c["recipient"] for c in InstanceCards(root).claim_new()] == ["ben@example.test"]  # nothing was marked while there was nobody to send to
