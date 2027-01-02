"""Challenging a posted brief: what is answered, when the brief is posted again, and what is left to others."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from typing import ClassVar

import pytest
from spine.approval.proposals import ProposalStore

from pm.adapters.tracker import ItemNotFoundError, TrackerItem
from pm.approval.audit import AUTO_APPROVER
from pm.briefchallenges.job import run_brief_challenge_tick
from pm.storage.db import get_connection, init_db

CHANNEL, TZ = "19:channel@thread.tacv2", "Asia/Colombo"
NOW = datetime(2027, 1, 4, 5, 0, tzinfo=timezone.utc)  # 10:30 that Monday in Colombo
LABEL = "*Agent: pm-demo · Project: DEMO · Channel: demo*\n\n"
BRIEF = (
    LABEL + "Morning brief — 2027-01-04\n\n**From Jira**\n\n## Blockers (1)\n- DEMO-2: Export fails (blocked 2 days)\n"
    "## Open risks (1)\n- RISK-001: Vendor access\n\n**From the team chat**\n\n- Nothing recorded."
)
NOW_UNBLOCKED = BRIEF.replace("## Blockers (1)\n- DEMO-2: Export fails (blocked 2 days)", "## Blockers (0)\n- none recorded")


class Tracker:
    statuses: ClassVar = {"DEMO-2": "Blocked", "DEMO-9": "To Do"}

    def change_prefixes(self):
        return ("DEMO",)

    def get_item(self, item_id):
        if item_id not in self.statuses:
            raise ItemNotFoundError(item_id)
        return TrackerItem(id=item_id, title="t", status="todo", status_label=self.statuses[item_id], sprint_id="s", created_at="2027-01-01")


def channel(path, *messages):
    """A summariser's database: (id, text, thread root, minutes from now, is the agent's)."""
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS members (id TEXT PRIMARY KEY, display_name TEXT, email TEXT);"
        "CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, channel_id TEXT, author_id TEXT, thread_root_id TEXT, posted_at TEXT,"
        " is_bot INT, is_system INT, is_deleted INT, body_raw TEXT);"
    )
    for ident, text, root, minutes, bot in messages:
        posted = (NOW + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
        conn.execute(
            "INSERT INTO messages VALUES (?, ?, ?, ?, ?, ?, 0, 0, ?)",
            (ident, CHANNEL, None if bot else "u1", root, posted, int(bot), "".join(f"<p>{line}</p>" for line in text.split("\n") if line)),
        )
    conn.commit()
    conn.close()


def posted(db, content=BRIEF, local_date="2027-01-04"):
    store = ProposalStore(db)
    proposal = store.create(
        type="morning_brief_publish", payload={"target_channel": CHANNEL, "local_date": local_date, "content": content},
        original_model_output={}, source_refs=[], idempotency_key=f"brief:{local_date}",
    )
    store.approve(proposal.id, approver_id=AUTO_APPROVER)
    conn = get_connection(db)
    conn.execute("UPDATE proposals SET status = 'applied' WHERE id = ?", (proposal.id,))
    conn.commit()
    conn.close()


@pytest.fixture()
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("DEB_KILL_SWITCH_FILE", str(tmp_path / "switch"))
    db, database, replies, rebuilt = tmp_path / "pm.db", tmp_path / "p1.db", [], [BRIEF]
    init_db(db)
    channel(database, ("brief-1", BRIEF, None, -150, True))
    posted(db)
    conn = get_connection(db)
    conn.execute("CREATE TABLE IF NOT EXISTS risks_marker (x)")
    conn.close()

    def tick(*, minutes=0, live=True):
        run_brief_challenge_tick(
            CHANNEL, db_path=db, tracker=Tracker(), database=database, timezone_name=TZ, live=live,
            now=NOW + timedelta(minutes=minutes), rebuild=lambda brief, moment: rebuilt[0],
            send_reply=lambda where, under, text: replies.append((under, text)),
        )

    def say(ident, text, root="brief-1", minutes=1):
        tick()  # the watch begins before the message
        channel(database, (ident, text, root, minutes, False))
        tick(minutes=minutes + 1)

    return type("Run", (), {"tick": staticmethod(tick), "say": staticmethod(say), "replies": replies, "rebuilt": rebuilt,
                            "db": db, "database": database})


def test_a_dispute_the_tracker_bears_out_gets_the_corrected_brief_in_the_same_thread(run):
    run.rebuilt[0] = NOW_UNBLOCKED
    run.say("m1", "DEMO-2 is not blocked anymore")

    [(under, text)] = run.replies
    assert under == "brief-1"
    assert "they have changed what the morning brief says" in text
    assert "- DEMO-2: Export fails (blocked 2 days)" in text and "- no longer listed" in text
    assert "Here is the morning brief as it stands now." in text and "## Blockers (0)" in text


def test_a_dispute_the_tracker_does_not_bear_out_says_what_it_holds_and_offers_the_move(run):
    run.say("m1", "DEMO-2 is not blocked anymore")

    [(_, text)] = run.replies
    assert "matches them, so I have not changed it" in text
    assert "DEMO-2 is Blocked in the tracker." in text
    assert "move DEMO-2 to Done" in text
    assert "Here is the" not in text


def test_links_and_the_signature_line_are_not_a_difference(run):
    linked = BRIEF.replace("- DEMO-2:", "- [DEMO-2](https://example.invalid/DEMO-2):")
    run.rebuilt[0] = linked + "\n\n*Made by pm-demo for DEMO, posted to demo.*\n"
    run.say("m1", "the brief is wrong")

    assert "matches them" in run.replies[0][1] and "Here is the" not in run.replies[0][1]


def test_a_brief_made_while_the_tracker_cannot_be_read_corrects_nothing(run):
    run.rebuilt[0] = LABEL + "Morning brief — 2027-01-04\n\n**From Jira**\n\nNot available: Jira could not be read."
    run.say("m1", "DEMO-2 is not blocked anymore")

    [(_, text)] = run.replies
    assert "I could not make the morning brief again just now" in text and "DEMO-2 is Blocked" in text


def test_the_same_message_is_answered_once(run):
    run.say("m1", "the brief is wrong")
    run.tick(minutes=5)

    [(_, text)] = run.replies
    assert "Tell me which ticket or risk you mean" in text


def test_a_missing_update_is_sent_to_the_summary_it_is_copied_from(run):
    run.say("m1", "my update is missing from the brief")

    assert "reply under that summary" in run.replies[0][1]


@pytest.mark.parametrize("text", [
    "who is DEMO-9 assigned to?",  # a plain question: DEB answers those
    "is DEMO-2 still blocked?",
    "move DEMO-2 to Done",  # a ticket change: pm.chatchanges does it
    "thanks, will look",
    "starting on DEMO-9 now",
])
def test_ordinary_replies_are_left_alone(run, text):
    run.say("m1", text)

    assert run.replies == []


def test_a_new_message_has_to_name_the_brief(run):
    run.say("m1", "the export is not finished", root=None)
    run.say("m2", "the morning brief is wrong about DEMO-2", root=None, minutes=3)

    assert [under for under, _ in run.replies] == ["brief-1"]


def test_an_older_brief_is_not_posted_again(run):
    posted(run.db, content=BRIEF.replace("2027-01-04", "2027-01-01"), local_date="2027-01-01")
    channel(run.database, ("brief-0", BRIEF.replace("2027-01-04", "2027-01-01"), None, -4000, True))
    run.rebuilt[0] = NOW_UNBLOCKED
    run.say("m1", "DEMO-2 is not blocked", root="brief-0")

    [(_, text)] = run.replies
    assert "That was the morning brief of 01 Jan" in text and "Here is the" not in text


def test_another_agents_brief_is_not_answered(run):
    channel(run.database, ("theirs", BRIEF.replace("pm-demo", "pm-other"), None, -100, True))
    run.say("m1", "the brief is wrong", root="theirs")

    assert run.replies == []


def test_an_agent_that_only_logs_does_not_look(run):
    run.tick(live=False)
    channel(run.database, ("m1", "the brief is wrong", "brief-1", 1, False))
    run.tick(minutes=2, live=False)

    assert run.replies == []
