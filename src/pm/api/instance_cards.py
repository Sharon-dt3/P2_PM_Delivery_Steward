"""The cards of every project's own P2 (pm.instance), answered for by this one card service (ADR-048).

A project's agent has no card service of its own: there is one agent per project, and one address and one flow serve this Mac. So this service reads
each instance folder under PM_INSTANCE_CARDS for what is waiting, says on each card which project it is and who it goes to (that project's
approvers), and runs a button press in a process of its own that has entered that instance (scripts/instance_card.py), so it is checked against that
project's approvers and written to that project's risk log. One project is never decided with another's settings.

Every card, this service's own and a peer's too, names a `recipient`: the flow posts the card to that address. A project with several approvers is
listed once for each, and the first to answer decides.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values
from spine.approval.proposals import ProposalNotFoundError, ProposalStore

from pm.approval import cards
from pm.approval.audit import audit_trail
from pm.storage.db import DEFAULT_DB_PATH

INSTANCES_ENV_VAR = "PM_INSTANCE_CARDS"
SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "instance_card.py"
TIMEOUT_SECONDS = 90.0

log = logging.getLogger(__name__)


class InstanceCardError(Exception):
    """A project's process did not answer. The message never holds a setting's value."""


Run = Callable[[Path, str, dict], dict]
"""(instance folder, command, what to send it) -> its answer. Raises InstanceCardError, never anything else."""


def _run(folder: Path, command: str, sent: dict) -> dict:
    try:
        done = subprocess.run(
            [sys.executable, str(SCRIPT), "--instance", str(folder), command],
            input=json.dumps(sent), capture_output=True, text=True, timeout=TIMEOUT_SECONDS, check=True,
        )
        return json.loads(done.stdout.strip().splitlines()[-1])
    except (OSError, subprocess.SubprocessError, ValueError, IndexError) as error:
        raise InstanceCardError(type(error).__name__) from None


def approver_list(text: str | None) -> tuple[str, ...]:
    """The addresses a PM_APPROVER_IDS setting lists, in its order, each once."""
    return tuple(dict.fromkeys(part.strip() for part in (text or "").split(",") if part.strip()))


def mailboxes(approvers: tuple[str, ...]) -> tuple[str, ...]:
    """The approvers a card can be posted to: an approver list may also hold a plain name, used at the command line."""
    return tuple(each for each in approvers if "@" in each)


def addressed(approvals: Iterable[dict], approvers: tuple[str, ...]) -> list[dict]:
    """Each card once for each approver, naming them as `recipient`. A card that names one already, or with no approver to name, is left as it is."""
    approvers = mailboxes(approvers)
    found: list[dict] = []
    for item in approvals:
        if "recipient" in item or not approvers:
            found.append(item)
        else:
            found.extend({**item, "recipient": approver} for approver in approvers)
    return found


def _labelled(item: dict, project: str) -> dict:
    """The card says which project it is for: one person may approve for several."""
    card = item.get("card") or {}
    heading = {"type": "TextBlock", "text": f"Project: {project}", "wrap": True, "weight": "Bolder", "isSubtle": True}
    return {**item, "project": project, "card": {**card, "body": [heading, *card.get("body", [])]}}


@dataclass(frozen=True)
class Instance:
    folder: Path
    database: Path
    approvers: tuple[str, ...]
    project: str


class InstanceCards:
    def __init__(self, root: Path | None, run: Run = _run) -> None:
        self._root = root
        self._run = run

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> InstanceCards:
        env = os.environ if env is None else env
        named = env.get(INSTANCES_ENV_VAR, "").strip()
        return cls(Path(named) if named else None)

    def instances(self) -> list[Instance]:
        """The projects that have a database, read afresh each time, so a new one needs no restart."""
        if self._root is None or not self._root.is_dir():
            return []
        found: list[Instance] = []
        for folder in sorted(self._root.iterdir()):
            settings, database = folder / ".env", folder / DEFAULT_DB_PATH
            if not settings.is_file() or not database.is_file():
                continue
            held = dotenv_values(settings, interpolate=False)
            found.append(Instance(folder, database, approver_list(held.get("PM_APPROVER_IDS")), held.get("PM_PROJECT_NAME") or folder.name))
        return found

    def claim_new(self) -> list[dict]:
        """The cards not handed out yet, each recorded as handed out in its own project. A project with no approver is skipped and nothing is marked."""
        return self._cards(cards.handle_claim_new)

    def list_pending(self) -> list[dict]:
        return self._cards(cards.handle_list_pending)

    def _cards(self, ask: Callable[..., dict]) -> list[dict]:
        found: list[dict] = []
        for instance in self.instances():
            if not mailboxes(instance.approvers):
                continue
            try:
                approvals = ask({}, db_path=instance.database)["approvals"]
            except Exception:
                log.warning("the cards of %s could not be read", instance.folder.name, exc_info=True)
                continue
            found.extend(addressed((_labelled(item, instance.project) for item in approvals), instance.approvers))
        return found

    def card_action(self, body: dict, user: str | None) -> dict | None:
        """The answer of the project that holds this proposal; None when none does."""
        owner = self._owner(str(body.get("proposal_id", "")))
        if owner is None:
            return None
        try:
            return self._run(owner.folder, "action", {"body": body, "user": user})
        except InstanceCardError as error:
            log.warning("%s did not answer a card action: %s", owner.folder.name, error)
            return {
                "proposal_id": body.get("proposal_id", ""),
                "outcome": "refused",
                "detail": "the project's agent did not answer; open DEB's Approvals page to see whether it was decided",
            }

    def decision_card(self, proposal_id: str) -> dict | None:
        owner = self._owner(proposal_id)
        if owner is None:
            return None
        return {"card": cards.decision_card(audit_trail(proposal_id, db_path=owner.database))}

    def _owner(self, proposal_id: str) -> Instance | None:
        for instance in self.instances():
            try:
                ProposalStore(instance.database).get(proposal_id)
            except ProposalNotFoundError:
                continue
            except Exception:
                log.warning("%s could not be asked who owns a proposal", instance.folder.name, exc_info=True)
                continue
            return instance
        return None
