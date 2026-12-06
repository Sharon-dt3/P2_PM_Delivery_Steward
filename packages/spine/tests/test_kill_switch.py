"""
DEB's kill switch (PL-04, ADR-020), as an agent sees it: one file, named by DEB_KILL_SWITCH_FILE, that
exists while the switch is pressed. Stand-in files in a temporary folder; the real flag is never read.
(P2's guarded_send does not look at it: see tests/unit/test_kill_switch_pm.py for what the agent does.)
"""
from __future__ import annotations

from pathlib import Path

import pytest
from spine.approval.kill_switch import KILL_SWITCH_VARIABLE, kill_switch_pressed


@pytest.fixture(autouse=True)
def _not_inherited(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(KILL_SWITCH_VARIABLE, raising=False)


@pytest.fixture
def flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "kill_switch.json"
    monkeypatch.setenv(KILL_SWITCH_VARIABLE, str(path))
    return path


def test_the_setting_is_the_one_deb_passes():
    assert KILL_SWITCH_VARIABLE == "DEB_KILL_SWITCH_FILE"


def test_with_no_setting_it_is_not_pressed():
    assert kill_switch_pressed() is False


def test_an_empty_setting_is_no_setting(monkeypatch):
    monkeypatch.setenv(KILL_SWITCH_VARIABLE, "")
    assert kill_switch_pressed() is False


def test_with_no_file_it_is_not_pressed(flag):
    assert kill_switch_pressed() is False


@pytest.mark.parametrize("content", ['{"by": "someone"}', "", "garbled", "[]"])
def test_a_file_there_is_pressed_whatever_is_in_it(flag, content):
    flag.write_text(content, encoding="utf-8")
    assert kill_switch_pressed() is True


def test_a_file_that_cannot_be_looked_at_is_pressed(flag, monkeypatch):
    """Fail closed: not being able to tell is never read as not pressed."""
    def refuse(path):
        raise PermissionError("no")

    monkeypatch.setattr("spine.approval.kill_switch.os.stat", refuse)
    assert kill_switch_pressed() is True


def test_it_is_looked_at_again_every_time(flag):
    assert kill_switch_pressed() is False
    flag.write_text("{}", encoding="utf-8")
    assert kill_switch_pressed() is True
    flag.unlink()
    assert kill_switch_pressed() is False


def test_a_pressed_refusal_is_a_refusal_like_any_other():
    """P1's code (which this repo's tests also run) raises it; whoever handles a refused send handles it too."""
    from spine.approval.write_guard import KillSwitchPressedError, WriteRefusedError

    assert issubclass(KillSwitchPressedError, WriteRefusedError)


def test_the_guard_here_does_not_look_at_the_switch_because_it_also_gates_writes_that_post_nothing(flag, tmp_path):
    """In this repo the guard gates a risk-log write, a tracker write and a report save as well as a post. The switch holds the
    posts (in the approval service); those other writes post nothing and go on."""
    from spine.approval.proposals import ProposalStore
    from spine.approval.write_guard import guarded_send
    from spine.storage.db import get_connection

    db = str(tmp_path / "g.db")
    conn = get_connection(db)
    conn.executescript(
        """
        CREATE TABLE proposals (id TEXT PRIMARY KEY, type TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL,
            original_model_output TEXT NOT NULL, source_refs TEXT NOT NULL, approver_id TEXT, created_at TEXT NOT NULL,
            decided_at TEXT, idempotency_key TEXT UNIQUE);
        CREATE TABLE write_log (id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id TEXT, action_type TEXT NOT NULL,
            target TEXT NOT NULL, payload TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT (datetime('now')));
        """
    )
    conn.commit()
    conn.close()
    store = ProposalStore(db)
    proposal = store.create(type="risk_log_write", payload={}, original_model_output={}, source_refs=[], idempotency_key="k")
    store.approve(proposal.id, approver_id="someone")
    flag.write_text("{}", encoding="utf-8")

    assert guarded_send(proposal.id, action_type="risk_log_write", target="R-1", send_fn=lambda: "written", db_path=db) == "written"
