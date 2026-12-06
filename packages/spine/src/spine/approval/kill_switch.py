"""
DEB's kill switch (PL-04, ADR-020), as an agent sees it: one file that exists while the switch is pressed.

DEB names the file in DEB_KILL_SWITCH_FILE for every program it starts, and this module is the only thing in the
agents that asks about it. It asks one question, whether the file is there, so what is inside it cannot go wrong.
It is looked at again every time, never remembered, so a release takes effect at the next send.

Fail closed: a file that is there but cannot be looked at counts as pressed. With no setting at all (a program DEB
did not start) there is nothing to look at and the switch is not pressed; DEB says in its console that it covers
what it started.
"""

from __future__ import annotations

import os

KILL_SWITCH_VARIABLE = "DEB_KILL_SWITCH_FILE"
HELD_BY_KILL_SWITCH = "held_by_kill_switch"
"""What a job reports for a send it held back because the switch is pressed: not sent, not failed, not done."""


def kill_switch_pressed() -> bool:
    path = os.environ.get(KILL_SWITCH_VARIABLE)
    if not path:
        return False
    try:
        os.stat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True
