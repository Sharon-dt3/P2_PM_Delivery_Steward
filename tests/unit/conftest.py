from __future__ import annotations

import os
from pathlib import Path as _Path

# The live risk log (risk_log/risks.csv) is data the delivery lead edits; tests run against
# the frozen original three so a legitimate edit can never break the suite. This must be set
# before anything imports pm.
_FROZEN_RISK_LOG = _Path(__file__).resolve().parents[2] / "src" / "pm" / "seed" / "fixtures" / "risk_log_seed.csv"
os.environ["PM_RISK_LOG_CSV"] = str(_FROZEN_RISK_LOG)
# The approvals the operator removed (pm.approval.gates) are on in the live .env, and a module-scoped fixture runs before any per-test pin: one that
# made a risk proposal then recorded it straight into the frozen log above (20 Dec 2026). So they are pinned off here too, before anything loads the .env.
for _gate in ("PM_AUTO_SAVE_REPORTS_FOR", "PM_AUTO_RECORD_RISKS", "PM_AUTO_TRACKER_COMMENTS_PER_DAY", "PM_PROPOSE_TRACKER_WHEN_READ_ONLY", "PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN", "PM_JIRA_COMMENT_PROJECTS", "PM_AZURE_DEVOPS_COMMENT_PROJECTS", "PM_CHAT_CHANGE_PROJECTS"):
    os.environ[_gate] = ""

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from spine.storage.db import run_migrations

from pm.seed.build import build_seed
from pm.storage.db import MIGRATIONS_DIR, get_connection


def _build_seeded_db(db_path: Path) -> None:
    run_migrations(db_path, MIGRATIONS_DIR)
    conn = get_connection(db_path)
    try:
        build_seed(conn)
    finally:
        conn.close()


@pytest.fixture()
def seeded_conn(tmp_path) -> Iterator[sqlite3.Connection]:
    """A fresh, fully migrated and seeded database per test, as an open
    connection -- built the same way scripts/seed.py builds the real
    one, just against a tmp_path file so tests never touch data/pm.db."""
    db_path = tmp_path / "pm_test.db"
    _build_seeded_db(db_path)
    conn = get_connection(db_path)
    yield conn
    conn.close()


@pytest.fixture()
def seeded_db_path(tmp_path) -> Path:
    """The same fresh, migrated and seeded database as seeded_conn, but
    as a file path rather than an open connection -- for the PM-04
    adapter mocks (TrackerMock/CodeHostMock/RiskLogMock), which each
    open and close their own connection per call rather than holding
    one open across calls."""
    db_path = tmp_path / "pm_adapter_test.db"
    _build_seeded_db(db_path)
    return db_path


@pytest.fixture(autouse=True)
def _tests_never_touch_the_real_supabase_mirror(monkeypatch, tmp_path):
    """The real .env turns the Supabase mirror on and holds its URL. The dashboard
    tests run the app, which calls load_dotenv() on that file, and a leaked setting
    once pushed a temporary test database over the real mirror. Pin it off for every
    test: load_dotenv() does not override a variable that is already set (even to
    an empty value), and tests that need the mirror set their own values."""
    monkeypatch.setenv("PM_SUPABASE_MIRROR", "0")
    monkeypatch.setenv("SUPABASE_DB_URL", "")
    monkeypatch.setenv("PM_RISK_LOG_SYNC", "0")  # likewise: no test may rewrite the committed risk log
    # The real .env can say PM_TRACKER=jira (and holds the Jira token). Without this pin, every test that reads the tracker would read the REAL Jira: slow, dependent on the
    # network, and no longer a test of the seeded data. load_dotenv() does not override a variable already set. Tests of the Jira tracker set their own values.
    monkeypatch.setenv("PM_TRACKER", "mock")
    # Approving a risk-log proposal WRITES to the risk log. Every test gets its own copy of the frozen original three, so a test that
    # approves one (or a regression that lets one through) can never edit the fixture the rest of the suite reads.
    own_copy = tmp_path / "risk_log_for_this_test.csv"
    own_copy.write_bytes(_FROZEN_RISK_LOG.read_bytes())
    monkeypatch.setenv("PM_RISK_LOG_CSV", str(own_copy))
    monkeypatch.setenv("PM_RISK_DETECTION", "0")  # risk detection is opt-in per test
    monkeypatch.setenv("PM_RISK_PROMOTION_CONFIG", str(tmp_path / "no_promotion_config.yaml"))  # no age requirement unless a test sets one
    monkeypatch.setenv("PM_RISK_PROMOTION_THRESHOLD_DAYS", "")
    monkeypatch.setenv("PM_COMMITMENT_FOLLOWUP", "0")  # commitment follow-up messages people: opt-in per test
    monkeypatch.setenv("PM_REPORTS_DIR", str(tmp_path / "reports"))  # an approved weekly report is saved to a file: never into the real data/reports
    monkeypatch.setenv("PM_WEEKLY_REPORT", "")  # the weekly report schedule is opt-in per test: the real .env turns it on for the live scheduler
    monkeypatch.setenv("PM_CHANNEL_REPOS", "")  # a channel's real git repositories are opt-in per test: the real .env turns them on for a live channel
    # The real .env now posts for real. The dashboard tests run the app, which calls load_dotenv() on that file, and a variable that is already
    # set is never overridden: so pin every setting that could make a test post anywhere, or schedule real channels, to its safe value.
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "mock")
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", "")
    monkeypatch.setenv("PM_CHANNEL_BRIEFS", "")
    monkeypatch.setenv("PM_AUTO_APPROVE", "0")
    monkeypatch.setenv("PM_AUTO_APPROVE_REQUIRES_FIRST_HUMAN", "")  # the live .env may drop the first-approval rule: a test gets the usual one
    monkeypatch.setenv("PM_PROPOSE_TRACKER_WHEN_READ_ONLY", "")  # the live .env proposes them for a read-only tracker: a test gets the usual rule
    for gate in ("PM_AUTO_SAVE_REPORTS_FOR", "PM_AUTO_RECORD_RISKS", "PM_AUTO_TRACKER_COMMENTS_PER_DAY"):
        monkeypatch.setenv(gate, "")  # the removed approvals (pm.approval.gates) are off unless a test switches one on
    monkeypatch.setenv("PM_CARD_MAX_AGE_DAYS", "")  # the live .env sets its own age limit for cards: a test gets the usual one unless it sets its own
    monkeypatch.setenv("PM_CHANNEL_BRIEF_LABEL", "")
    monkeypatch.setenv("P1_DB_PATH", str(tmp_path / "no_p1_ledger.db"))  # and no test may read the real P1 nudge ledger


@pytest.fixture(autouse=True)
def _forget_the_last_project_list():
    """The last list of projects a tracker gave is kept in the module; one test's list must not be another's fallback."""
    from pm.item_keys import reset_last_good

    reset_last_good()
    yield
    reset_last_good()


@pytest.fixture(autouse=True)
def _no_live_kill_switch(monkeypatch):
    """DEB's kill switch (PL-04) is found through a setting DEB gives the programs it starts. A test run from such a shell must not
    find the live flag, so every test starts without it; a test that needs it sets it itself."""
    monkeypatch.delenv("DEB_KILL_SWITCH_FILE", raising=False)
