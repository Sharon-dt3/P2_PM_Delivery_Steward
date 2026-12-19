"""Other card services this one speaks for, so one flow and one address serve every P2.

Each P2 keeps its own database, its own publisher and its own list of approvers, so each has its own card service. The Power Automate
flow asks one address. That service answers for itself and passes the flow's three questions on to the peers it is told about:

  /claim_new_approvals and /list_pending_approvals   its own cards, then each peer's.
  /card_action and /get_decision_card                the service that owns the proposal answers; this one when it does, else the
                                                     first peer that does.

A peer stays in charge of what it owns. Nothing here reads a peer's database or approves anything for it: it asks the peer's own service,
over this Mac's own loopback address only, with the same shared key (PM_COPILOT_API_KEY), so the key is never sent anywhere else.
A peer that is down or answers badly is skipped and logged, so the cards of the others still arrive.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from urllib.parse import urlsplit

PEERS_ENV_VAR = "PM_PEER_CARD_SERVICES"
KEY_ENV_VAR = "PM_COPILOT_API_KEY"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
TIMEOUT_SECONDS = 5.0

log = logging.getLogger(__name__)

Post = Callable[[str, dict, dict[str, str]], dict]
"""(address, body, headers) -> the answer as JSON. Raises PeerError, never anything else."""


class PeerSettingError(ValueError):
    """A peer address that may not be used. The message names the setting, never a key."""


class PeerError(Exception):
    """A peer did not answer, or answered with something other than JSON."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def _post(address: str, body: dict, headers: dict[str, str]) -> dict:
    request = urllib.request.Request(
        address, json.dumps(body).encode("utf-8"), {"Content-Type": "application/json", **headers}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as error:
        raise PeerError(f"answered HTTP {error.code}", error.code) from None
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        raise PeerError("did not answer") from None


def peer_addresses(text: str | None) -> tuple[str, ...]:
    """The addresses a setting lists, comma separated. Each must be on this Mac itself: the shared key goes with every request."""
    found = tuple(part.strip().rstrip("/") for part in (text or "").split(",") if part.strip())
    for address in found:
        parts = urlsplit(address)
        if parts.scheme != "http" or parts.hostname not in LOOPBACK:
            raise PeerSettingError(f"{PEERS_ENV_VAR} may only name http addresses on this Mac (127.0.0.1 or localhost)")
    return found


class PeerCards:
    def __init__(self, addresses: tuple[str, ...], key: str | None, post: Post = _post) -> None:
        self._addresses = addresses
        self._key = key
        self._post = post

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> PeerCards:
        env = os.environ if env is None else env
        return cls(peer_addresses(env.get(PEERS_ENV_VAR)), env.get(KEY_ENV_VAR))

    def claim_new(self) -> list[dict]:
        """The cards each peer has not handed out yet: each peer records them as handed out, as it would for the flow itself."""
        return self._cards("/claim_new_approvals")

    def list_pending(self) -> list[dict]:
        return self._cards("/list_pending_approvals")

    def card_action(self, body: dict, user: str | None) -> dict | None:
        """The answer of the peer that owns this proposal; None when none does."""
        owner = self._owner(str(body.get("proposal_id", "")))
        if owner is None:
            return None
        headers = {"X-Authenticated-User": user} if user else {}
        try:
            return self._ask(owner, "/card_action", body, headers)
        except PeerError as error:
            log.warning("a peer card service %s to a card action", error)
            return {
                "proposal_id": body.get("proposal_id", ""),
                "outcome": "refused",
                "detail": "the card service that owns this proposal did not answer; nothing was decided, try again",
            }

    def decision_card(self, proposal_id: str) -> dict | None:
        owner = self._owner(proposal_id)
        if owner is None:
            return None
        try:
            return self._ask(owner, "/get_decision_card", {"proposal_id": proposal_id})
        except PeerError:
            return None

    def _owner(self, proposal_id: str) -> str | None:
        """The first peer that knows the proposal: one that has it answers /get_decision_card, one that has not says 404."""
        for address in self._addresses:
            try:
                self._ask(address, "/get_decision_card", {"proposal_id": proposal_id})
            except PeerError as error:
                if error.status != 404:
                    log.warning("a peer card service %s when asked who owns a proposal", error)
                continue
            return address
        return None

    def _cards(self, path: str) -> list[dict]:
        found: list[dict] = []
        for address in self._addresses:
            try:
                found.extend(self._ask(address, path, {}).get("approvals", []))
            except PeerError as error:
                log.warning("a peer card service %s to %s", error, path)
        return found

    def _ask(self, address: str, path: str, body: dict, headers: dict[str, str] | None = None) -> dict:
        key = {"X-API-Key": self._key} if self._key else {}
        return self._post(address + path, body, {**key, **(headers or {})})
