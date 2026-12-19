"""One flow, one address, every P2: a card service answers for itself and for the peers it is told about.

The peers here are stand-ins that answer in process; nothing is started and nothing leaves this machine. What is shown: a peer's new cards come
out with this service's own, a card pressed for a peer's proposal goes to that peer and no other, the shared key goes only to an address on
this Mac, and a peer that is down costs the others nothing.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from spine.approval.proposals import ProposalStore

from pm.api import copilot_studio_api as api
from pm.api.peer_cards import (
    PEERS_ENV_VAR,
    PeerCards,
    PeerError,
    PeerSettingError,
    peer_addresses,
)

KEY = "test-key"
PEER = "http://127.0.0.1:8766"
OTHER = "http://127.0.0.1:8767"


class Peers:
    """Stand-in peer services: each knows some proposals and hands out some cards. Remembers what it was asked and with which headers."""

    def __init__(self, cards: dict[str, list[dict]] | None = None, owns: dict[str, set[str]] | None = None, down: set[str] = frozenset()):
        self.cards = cards or {}
        self.owns = owns or {}
        self.down = set(down)
        self.asked: list[tuple[str, dict, dict]] = []

    def __call__(self, address: str, body: dict, headers: dict[str, str]) -> dict:
        path = address.rsplit("/", 1)[-1]
        base = address[: -len(path) - 1]
        self.asked.append((address, body, headers))
        if base in self.down:
            raise PeerError("did not answer")
        if path in ("claim_new_approvals", "list_pending_approvals"):
            return {"approvals": self.cards.get(base, [])}
        if path == "get_decision_card":
            if body["proposal_id"] not in self.owns.get(base, set()):
                raise PeerError("answered HTTP 404", 404)
            return {"card": {"for": body["proposal_id"], "by": base}}
        if path == "card_action":
            return {"proposal_id": body["proposal_id"], "outcome": "rejected", "detail": f"decided by {base}"}
        raise AssertionError(address)


def card(pid: str) -> dict:
    return {"proposal_id": pid, "type": "weekly_status_report", "card": {}}


def test_addresses_are_listed_by_comma_and_only_this_mac_is_allowed() -> None:
    assert peer_addresses(" http://127.0.0.1:8766/, http://localhost:8767 ") == (PEER, "http://localhost:8767")
    assert peer_addresses(None) == () and peer_addresses("  ") == ()


@pytest.mark.parametrize("text", ["https://127.0.0.1:8766", "http://example.com:8766", "http://192.168.1.5:8766", "127.0.0.1:8766"])
def test_an_address_off_this_mac_or_not_plain_http_is_refused_because_the_key_goes_with_every_request(text: str) -> None:
    with pytest.raises(PeerSettingError) as raised:
        peer_addresses(text)

    assert PEERS_ENV_VAR in str(raised.value)
    assert "example.com" not in str(raised.value)


def test_each_peers_new_cards_are_collected_and_only_the_shared_key_is_sent() -> None:
    peers = Peers(cards={PEER: [card("a")], OTHER: [card("b"), card("c")]})

    found = PeerCards((PEER, OTHER), KEY, peers).claim_new()

    assert [c["proposal_id"] for c in found] == ["a", "b", "c"]
    assert {tuple(h) for _, _, h in peers.asked} == {("X-API-Key",)}
    assert {h["X-API-Key"] for _, _, h in peers.asked} == {KEY}


def test_a_peer_that_is_down_is_skipped_and_the_others_still_come() -> None:
    peers = Peers(cards={OTHER: [card("b")]}, down={PEER})

    assert [c["proposal_id"] for c in PeerCards((PEER, OTHER), KEY, peers).claim_new()] == ["b"]


def test_with_no_peers_nothing_is_asked() -> None:
    peers = Peers()

    assert PeerCards((), KEY, peers).claim_new() == []
    assert PeerCards((), KEY, peers).card_action({"proposal_id": "a", "action": "reject"}, "sharon") is None
    assert peers.asked == []


def test_a_card_action_goes_to_the_peer_that_owns_the_proposal_with_who_pressed_it() -> None:
    peers = Peers(owns={OTHER: {"x"}})

    answered = PeerCards((PEER, OTHER), KEY, peers).card_action({"proposal_id": "x", "action": "reject"}, "sharon")

    assert answered is not None and answered["detail"] == f"decided by {OTHER}"
    action = [(a, h) for a, _, h in peers.asked if a.endswith("/card_action")]
    assert action == [(OTHER + "/card_action", {"X-API-Key": KEY, "X-Authenticated-User": "sharon"})]


def test_a_proposal_no_peer_holds_is_nobodys_and_nothing_is_decided() -> None:
    peers = Peers(owns={PEER: {"y"}})

    assert PeerCards((PEER,), KEY, peers).card_action({"proposal_id": "x", "action": "reject"}, "sharon") is None
    assert not any(a.endswith("/card_action") for a, _, _ in peers.asked)


def test_an_owner_that_goes_quiet_between_the_two_questions_is_refused_in_words_not_guessed_at() -> None:
    class Flaky(Peers):
        def __call__(self, address, body, headers):
            if address.endswith("/card_action"):
                raise PeerError("did not answer")
            return super().__call__(address, body, headers)

    answered = PeerCards((PEER,), KEY, Flaky(owns={PEER: {"x"}})).card_action({"proposal_id": "x", "action": "approve"}, "sharon")

    assert answered is not None and answered["outcome"] == "refused"
    assert "nothing was decided" in answered["detail"]


# ---- through the API -------------------------------------------------------------------------------------------------------------------

def make(db, n: int) -> str:
    return ProposalStore(db).create(
        type="morning_brief_publish", payload={"target_channel": f"19:c{n}@thread.tacv2", "local_date": "2026-10-08", "content": f"Brief {n}"},
        original_model_output={"content": f"Brief {n}"}, source_refs=[], idempotency_key=f"peer-brief-{n}",
    ).id


@pytest.fixture()
def serving(seeded_db_path, monkeypatch):
    """This service, on a copy of the seeded database, with a stand-in peer that owns proposal "theirs" and has the card "theirs" waiting."""
    monkeypatch.setenv("PM_DB_PATH", str(seeded_db_path))
    monkeypatch.setenv("PM_COPILOT_API_KEY", KEY)
    monkeypatch.setenv("PM_APPROVER_IDS", "sharon")
    peers = Peers(cards={PEER: [card("theirs")]}, owns={PEER: {"theirs"}})
    api.app.dependency_overrides[api.get_peers] = lambda: PeerCards((PEER,), KEY, peers)
    yield TestClient(api.app), peers, seeded_db_path
    api.app.dependency_overrides.pop(api.get_peers, None)


HEADERS = {"X-API-Key": KEY, "X-Authenticated-User": "sharon"}


def test_the_flow_collects_this_services_new_cards_and_the_peers_in_one_answer(serving) -> None:
    client, _, db = serving
    mine = make(db, 1)

    ids = [a["proposal_id"] for a in client.post("/claim_new_approvals", headers=HEADERS).json()["approvals"]]

    assert ids == [mine, "theirs"]
    assert [a["proposal_id"] for a in client.post("/claim_new_approvals", headers=HEADERS).json()["approvals"]] == ["theirs"]  # mine is handed out once


def test_pending_cards_are_listed_from_both_without_claiming_this_ones(serving) -> None:
    client, _, db = serving
    mine = make(db, 1)

    ids = [a["proposal_id"] for a in client.post("/list_pending_approvals", headers=HEADERS).json()["approvals"]]

    assert ids == [mine, "theirs"]


def test_a_card_for_this_services_own_proposal_is_decided_here_and_no_peer_is_asked_to_decide(serving) -> None:
    client, peers, db = serving
    mine = make(db, 1)

    answer = client.post("/card_action", json={"action": "reject", "proposal_id": mine}, headers=HEADERS).json()

    assert answer["outcome"] == "rejected"
    assert ProposalStore(db).get(mine).status == "rejected"
    assert peers.asked == []


def test_a_card_for_a_peers_proposal_is_passed_to_that_peer_and_leaves_this_database_alone(serving) -> None:
    client, peers, db = serving
    before = ProposalStore(db).list_by_status("pending")

    answer = client.post("/card_action", json={"action": "reject", "proposal_id": "theirs"}, headers=HEADERS).json()

    assert answer == {"proposal_id": "theirs", "outcome": "rejected", "detail": f"decided by {PEER}"}
    assert ProposalStore(db).list_by_status("pending") == before
    assert any(a == PEER + "/card_action" and h["X-Authenticated-User"] == "sharon" for a, _, h in peers.asked)


def test_a_proposal_nobody_holds_is_refused_by_this_service_as_before(serving) -> None:
    client, _, _ = serving

    answer = client.post("/card_action", json={"action": "reject", "proposal_id": "nobody"}, headers=HEADERS).json()

    assert answer["outcome"] == "refused"


def test_the_decision_card_comes_from_whoever_owns_the_proposal(serving) -> None:
    client, _, db = serving
    mine = make(db, 1)

    assert client.post("/get_decision_card", json={"proposal_id": "theirs"}, headers=HEADERS).json() == {"card": {"for": "theirs", "by": PEER}}
    assert client.post("/get_decision_card", json={"proposal_id": mine}, headers=HEADERS).status_code == 200
    assert client.post("/get_decision_card", json={"proposal_id": "nobody"}, headers=HEADERS).status_code == 404


def test_the_peers_still_need_the_key_to_be_asked_of_this_service_at_all(serving) -> None:
    client, peers, _ = serving

    assert client.post("/claim_new_approvals").status_code == 401
    assert peers.asked == []


def test_an_address_setting_off_this_mac_stops_the_service_from_answering_rather_than_sending_the_key_there(seeded_db_path, monkeypatch) -> None:
    monkeypatch.setenv("PM_DB_PATH", str(seeded_db_path))
    monkeypatch.setenv("PM_COPILOT_API_KEY", KEY)
    monkeypatch.setenv(PEERS_ENV_VAR, "http://example.com:8766")

    reply = TestClient(api.app).post("/claim_new_approvals", headers=HEADERS)

    assert reply.status_code == 500
    assert "example.com" not in reply.text
