"""DEB's kill switch (PL-04) is found through a setting DEB gives the programs it starts. A test run from such a shell must
not find the live flag, so every test starts without it; a test that needs it sets it itself."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _no_live_kill_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEB_KILL_SWITCH_FILE", raising=False)
