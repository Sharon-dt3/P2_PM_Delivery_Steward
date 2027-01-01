"""Ticket changes asked for in chat (pm.chatchanges). Every tracker here is a stand-in: nothing reaches Jira, Azure DevOps or Teams."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone

import azure_devops_fake as ado
import httpx
import pytest
from spine.approval.proposals import APPLIED, APPROVED, ProposalStore
from test_jira_tracker import FakeJira, issue
from test_jira_tracker import tracker as jira_tracker

from pm.adapters.jira_tracker import JiraError
from pm.adapters.teams import reply_in_thread
from pm.adapters.tracker import StatusMove, Tracker, TrackerReadOnlyError
from pm.approval import service
from pm.chatchanges.apply import CHANGE_TYPE
from pm.chatchanges.decide import choose
from pm.chatchanges.job import run_chat_change_tick
from pm.instance import enter
from pm.scheduling import chat_changes
from pm.storage.db import init_db

CHANNEL = "19:test@thread.tacv2"
NOW = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc)
EMAIL, NAME = "dev@example.invalid", "Dev Person"


class MovingJira(FakeJira):
    """The stand-in Jira, with moves: the statuses offered, who can be given a ticket, and a refusal on demand."""

    def __init__(self, issues, *, offers=("To Do", "In Progress", "Blocked", "Done"), members=((EMAIL, NAME),), refuse=None, **kw):
        super().__init__(issues, **kw)
        self.offers, self.members, self.refuse = offers, members, refuse

    def __call__(self, request):
        path = request.url.path
        if path.endswith("/transitions"):
            self.requests.append(request)
            key = path.split("/")[-2]
            found = next((i for i in self.issues if i["key"] == key), None)
            if found is None:
                return httpx.Response(404, json={})
            if request.method == "GET":
                return httpx.Response(200, json={"transitions": [{"id": str(n), "to": {"name": s}} for n, s in enumerate(self.offers, 1)]})
            if self.refuse:
                return httpx.Response(self.refuse, json={})
            wanted = json.loads(request.content)["transition"]["id"]
            found["fields"]["status"] = {"name": self.offers[int(wanted) - 1], "statusCategory": {"key": "new"}}
            return httpx.Response(204)
        if path == "/rest/api/3/user/assignable/search":
            self.requests.append(request)
            query = request.url.params["query"].lower()
            return httpx.Response(200, json=[{"emailAddress": e, "displayName": n} for e, n in self.members if query in (e.lower(), n.lower())])
        return super().__call__(request)

    @property
    def moved(self):
        return [r for r in self.requests if r.method == "POST" and r.url.path.endswith("/transitions")]

    def status(self, key):
        return next(i for i in self.issues if i["key"] == key)["fields"]["status"]["name"]


class Model:
    """Answers with what the test says the model read; records that it was asked."""

    def __init__(self, *changes, kind="change"):
        self.reply, self.prompts = {"kind": kind, "changes": list(changes)}, []

    def generate(self, prompt, **_):
        self.prompts.append(prompt)
        return type("R", (), {"text": json.dumps(self.reply), "cache_hit": False})()


def wanted(ticket="RSA-1", words="in progress", status="in_progress"):
    return {"ticket": ticket, "words": words, "status": status}


def chat(path, *messages):
    """A summariser's database holding these messages: (id, text, thread root, minutes after the watch began)."""
    conn = sqlite3.connect(path)
    conn.executescript(
        "CREATE TABLE IF NOT EXISTS members (id TEXT PRIMARY KEY, display_name TEXT, email TEXT);"
        "CREATE TABLE IF NOT EXISTS messages (id TEXT PRIMARY KEY, channel_id TEXT, author_id TEXT, thread_root_id TEXT, posted_at TEXT,"
        " is_bot INT, is_system INT, is_deleted INT, body_raw TEXT);"
    )
    conn.execute("INSERT OR IGNORE INTO members VALUES ('u1', ?, ?)", (NAME, EMAIL))
    for ident, text, root, minutes in messages:
        posted = (NOW + timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")
        conn.execute("INSERT INTO messages VALUES (?, ?, 'u1', ?, ?, 0, 0, 0, ?)", (ident, CHANNEL, root, posted, f"<p>{text}</p>"))
    conn.commit()
    conn.close()


@pytest.fixture()
def run(tmp_path, monkeypatch):
    monkeypatch.setenv("PM_CHAT_CLAIMS_DIR", str(tmp_path / "claims"))
    monkeypatch.setenv("DEB_KILL_SWITCH_FILE", str(tmp_path / "switch"))
    db, database, replies = tmp_path / "pm.db", tmp_path / "p1.db", []
    init_db(db)
    chat(database)

    def tick(tracker, model, *, live=True, later=0, send=None, agent_db=None):
        run_chat_change_tick(
            CHANNEL, db_path=agent_db or db, tracker=tracker, database=database, gateway=model, live=live, now=NOW + timedelta(minutes=later),
            send_reply=send or (lambda channel, under, text: replies.append((under, text))),
        )

    def post(*messages):
        chat(database, *messages)

    return type("Run", (), {"tick": staticmethod(tick), "post": staticmethod(post), "replies": replies, "db": db, "tmp": tmp_path})


def world(status="Blocked", *, change=("RSA",), **kw):
    fake = MovingJira([issue("RSA-1", status=status)], **kw)
    return fake, jira_tracker(fake, change_projects=change)


def ask(run, fake_and_tracker, text, model, **kw):
    """Start watching, post one message a minute later, and look again."""
    _, tracker = fake_and_tracker
    run.tick(tracker, model)
    run.post(("m1", text, None, 1))
    run.tick(tracker, model, later=2, **kw)


def test_a_clear_request_moves_the_ticket_at_once_says_who_asked_and_replies_in_the_thread(run):
    fake, tracker = world()
    ask(run, (fake, tracker), "RSA-1 isn't blocked anymore, move it to In Progress", Model(wanted()))

    assert fake.status("RSA-1") == "In Progress"
    assert run.replies == [("m1", "RSA-1 moved from Blocked to In Progress.")]
    note = json.dumps(fake.comments["RSA-1"][0]["body"])
    assert "Moved from Blocked to In Progress by DEB, asked by Dev Person" in note
    changes = [p for p in ProposalStore(run.db).list_by_status(APPLIED) if p.type == CHANGE_TYPE]
    assert [(p.payload["ticket"], p.payload["from"], p.payload["to"], p.approver_id) for p in changes] == [("RSA-1", "Blocked", "In Progress", "system:auto-approve")]


def test_the_same_message_is_dealt_with_once(run):
    fake, tracker = world()
    model = Model(wanted())
    ask(run, (fake, tracker), "move RSA-1 to in progress", model)
    run.tick(tracker, model, later=3)
    assert len(fake.moved) == 1 and len(run.replies) == 1 and len(model.prompts) == 1


def test_a_second_agent_reading_the_same_channel_does_nothing(run):
    fake, tracker = world()
    other = run.tmp / "other.db"
    init_db(other)
    run.tick(tracker, Model(wanted()), agent_db=other)
    ask(run, (fake, tracker), "move RSA-1 to in progress", Model(wanted()))
    run.tick(tracker, Model(wanted()), later=3, agent_db=other)
    assert len(fake.moved) == 1 and len(run.replies) == 1


def test_nothing_said_before_the_watch_began_is_acted_on(run):
    fake, tracker = world()
    run.post(("old", "move RSA-1 to done", None, -5))
    run.tick(tracker, Model(wanted(words="done", status="done")))
    run.tick(tracker, Model(wanted(words="done", status="done")), later=1)
    assert not fake.moved and not run.replies


@pytest.mark.parametrize(("change", "live"), [(("RSA",), False), ((), True)])
def test_an_agent_that_only_logs_or_has_no_project_to_change_does_not_look(run, change, live):
    fake, tracker = world(change=change)
    model = Model(wanted())
    ask(run, (fake, tracker), "move RSA-1 to in progress", model, live=live)
    assert not fake.moved and not run.replies and not model.prompts


def test_the_kill_switch_holds_the_change(run):
    fake, tracker = world()
    model = Model(wanted())
    run.tick(tracker, model)
    (run.tmp / "switch").write_text("pressed")
    run.post(("m1", "move RSA-1 to in progress", None, 1))
    run.tick(tracker, model, later=2)
    assert not fake.moved and not model.prompts
    (run.tmp / "switch").unlink()
    run.tick(tracker, model, later=3)
    assert fake.status("RSA-1") == "In Progress"


def test_a_report_about_a_ticket_changes_nothing(run):
    fake, tracker = world()
    ask(run, (fake, tracker), "RSA-1 is done", Model(kind="other"))
    assert not fake.moved and not run.replies


def test_a_ticket_the_message_does_not_name_is_asked_about_not_guessed(run):
    fake, tracker = world()
    ask(run, (fake, tracker), "please move it to in progress", Model(wanted(ticket="RSA-1")))
    assert not fake.moved
    assert "Which one do you mean?" in run.replies[0][1]


def test_talk_that_names_no_ticket_and_no_status_gets_no_answer(run):
    fake, tracker = world()
    ask(run, (fake, tracker), "can we move the standup", Model(wanted(ticket="", words="", status="unclear")))
    assert not fake.moved and not run.replies


def test_a_reply_in_a_thread_about_one_ticket_moves_that_ticket(run):
    fake, tracker = world()
    run.tick(tracker, Model(wanted()))
    run.post(("root", "RSA-1 is blocked on access", None, -30), ("m1", "sorted now, move it to in progress", "root", 1))
    run.tick(tracker, Model(wanted()), later=2)
    assert fake.status("RSA-1") == "In Progress" and run.replies[0][0] == "root"


def test_another_projects_ticket_is_left_to_its_own_agent(run):
    fake, tracker = world()
    model = Model(wanted(ticket="FSP-3"))
    run.tick(tracker, model)
    run.post(("root", "FSP-3 is blocked", None, -30), ("m1", "move it to in progress", "root", 1), ("m2", "move FSP-3 to in progress", None, 1))
    run.tick(tracker, model, later=2)
    assert not fake.moved and not run.replies


def test_someone_not_on_the_project_changes_nothing(run):
    fake, tracker = world(members=(("someone@example.invalid", "Someone Else"),))
    ask(run, (fake, tracker), "move RSA-1 to in progress", Model(wanted()))
    assert not fake.moved
    assert "could not confirm that you are on its project" in run.replies[0][1]


def test_a_ticket_that_does_not_exist_is_said(run):
    fake, tracker = world()
    ask(run, (fake, tracker), "move RSA-9 to in progress", Model(wanted(ticket="RSA-9")))
    assert not fake.moved and run.replies == [("m1", "I could not find RSA-9, so I have not changed anything.")]


def test_a_ticket_already_there_is_left_alone(run):
    fake, tracker = world("In Progress")
    ask(run, (fake, tracker), "move RSA-1 to in progress", Model(wanted()))
    assert not fake.moved and run.replies[0][1] == "RSA-1 is already In Progress, so I have not changed it."


def test_a_refused_move_is_said_and_can_be_retried(run):
    fake, tracker = world(refuse=403)
    ask(run, (fake, tracker), "move RSA-1 to in progress", Model(wanted()))
    assert "I could not change RSA-1" in run.replies[0][1] and "may not move tickets" in run.replies[0][1]
    assert fake.status("RSA-1") == "Blocked" and "RSA-1" not in fake.comments

    held = [p for p in ProposalStore(run.db).list_by_status(APPROVED) if p.type == CHANGE_TYPE]
    fake.refuse = None  # the token has been given the right
    result = service.send_approved(held[0].id, db_path=run.db, tracker=tracker)
    assert result.outcome == service.APPLIED_OUTCOME and fake.status("RSA-1") == "In Progress"


def test_a_retry_leaves_a_ticket_that_has_since_moved_elsewhere(run):
    fake, tracker = world(refuse=403)
    ask(run, (fake, tracker), "move RSA-1 to in progress", Model(wanted()))
    held = [p for p in ProposalStore(run.db).list_by_status(APPROVED) if p.type == CHANGE_TYPE]
    fake.refuse = None
    fake.issues[0]["fields"]["status"]["name"] = "Done"
    result = service.send_approved(held[0].id, db_path=run.db, tracker=tracker)
    assert result.outcome == service.REFUSED and fake.status("RSA-1") == "Done"


def test_an_answer_that_fails_to_send_is_sent_on_the_next_look_and_the_ticket_is_moved_once(run):
    fake, tracker = world()

    def down(*_):
        raise RuntimeError("flow down")

    model = Model(wanted())
    ask(run, (fake, tracker), "move RSA-1 to in progress", model, send=down)
    run.tick(tracker, model, later=3)
    assert run.replies == [("m1", "RSA-1 moved from Blocked to In Progress.")] and len(fake.moved) == 1


def test_jira_is_still_read_only_outside_the_named_projects():
    fake, tracker = world(change=("OTHER",))
    with pytest.raises(TrackerReadOnlyError):
        tracker.transition("RSA-1", "In Progress")
    assert not fake.moved


def test_jira_will_not_move_a_ticket_to_a_status_it_does_not_offer():
    fake, tracker = world(offers=("Done",))
    with pytest.raises(JiraError, match="does not offer"):
        tracker.transition("RSA-1", "In Progress")
    assert not fake.moved


MOVES = [StatusMove("To Do", "backlog"), StatusMove("In Progress", "in_progress"), StatusMove("In Review", "in_review"),
         StatusMove("Testing", "in_review"), StatusMove("Resolved", "done")]


@pytest.mark.parametrize(("words", "group", "kind", "target"), [
    ("in progress", "in_progress", "move", "In Progress"),
    ("resolve", "done", "move", "Resolved"),
    ("close", "done", "move", "Resolved"),
    ("testing", "in_review", "move", "Testing"),
    ("review", "in_review", "ask", None),
    ("blocked", "blocked", "already", "Blocked"),
    ("", None, "ask", None),
])
def test_the_status_meant_is_one_the_tracker_offers_or_the_agent_asks(words, group, kind, target):
    choice = choose(words, group, StatusMove("Blocked", "blocked"), MOVES)
    assert (choice.kind, choice.target) == (kind, target)


class MovingAdo(ado.FakeAzureDevOps):
    STATES = ("New", "Active", "Blocked", "Closed")

    def __call__(self, request):
        path = request.url.path
        if path.endswith("/states"):
            self.requests.append(request)
            return httpx.Response(200, json={"value": [{"name": s, "category": "InProgress"} for s in self.STATES] + [{"name": "Removed", "category": "Removed"}]})
        if request.method == "PATCH":
            self.requests.append(request)
            assert request.headers["content-type"] == "application/json-patch+json"
            change = json.loads(request.content)[0]
            self.items[int(path.rsplit("/", 1)[1])]["fields"][change["path"].removeprefix("/fields/")] = change["value"]
            return httpx.Response(200, json={})
        return super().__call__(request)


def test_azure_devops_moves_a_work_item_for_a_team_member_and_notes_who_asked(run):
    fake = MovingAdo([ado.work(3, state="Blocked")], teams={"t1": [{"uniqueName": EMAIL, "displayName": NAME}]})
    tracker = ado.tracker(fake, change_projects=(ado.PROJECT,))
    ask(run, (fake, tracker), "FSP-3 is unblocked, set it to active", Model(wanted(ticket="FSP-3", words="active")))
    assert fake.items[3]["fields"]["System.State"] == "Active"
    assert run.replies == [("m1", "FSP-3 moved from Blocked to Active.")]
    assert "asked by Dev Person" in fake.comments[3][0][0]["text"]
    assert [m.name for m in tracker.status_moves("FSP-3")] == ["New", "Blocked", "Closed"]


def test_azure_devops_is_still_read_only_unless_the_project_is_named():
    fake = MovingAdo([ado.work(3)])
    with pytest.raises(TrackerReadOnlyError):
        ado.tracker(fake).transition("FSP-3", "Active")
    assert ado.tracker(fake).change_prefixes() == () and not fake.writes


def test_a_tracker_that_does_not_say_otherwise_moves_nothing_on_a_chat_request():
    assert Tracker.change_prefixes(object()) == ()


def test_a_reply_goes_through_the_flow_with_the_message_it_answers(monkeypatch):
    monkeypatch.setenv("TEAMS_PUBLISHER_MODE", "power_automate")
    monkeypatch.setenv("POWER_AUTOMATE_FLOW_URL", "https://flow.example.invalid/run?sig=not-a-real-one")
    monkeypatch.setenv("PM_TEAMS_TEAM_ID", "team-1")
    sent = []

    def flow(request):
        sent.append(json.loads(request.content))
        return httpx.Response(202)

    reply_in_thread(CHANNEL, "m1", "done", transport=httpx.MockTransport(flow))
    assert sent == [{"action_type": "channel_reply", "target": CHANNEL, "content": "done", "message_id": "m1", "team_id": "team-1"}]


@pytest.mark.parametrize(("own", "allowed"), [
    ({"PM_JIRA_PROJECTS": "BA"}, "BA"),
    ({"PM_JIRA_PROJECTS": "*"}, ""),
    ({}, ""),  # never the main agent's
    ({"PM_JIRA_PROJECTS": "BA", "PM_CHAT_CHANGE_PROJECTS": ""}, ""),
])
def test_a_projects_own_agent_may_move_its_own_projects_tickets(tmp_path, monkeypatch, own, allowed):
    main = tmp_path / "main.env"
    main.write_text("PM_CHAT_CHANGE_PROJECTS=DEB\n", encoding="utf-8")
    folder = tmp_path / "instance"
    folder.mkdir()
    (folder / ".env").write_text("".join(f"{k}={v}\n" for k, v in {"BASE_SETTINGS": "../main.env", **own}.items()), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    environ: dict[str, str] = {}
    enter(folder, environ, main_settings=main)
    assert environ["PM_CHAT_CHANGE_PROJECTS"] == allowed


def test_the_watch_is_off_unless_a_project_is_named(monkeypatch):
    monkeypatch.setenv("PM_CHAT_CHANGE_PROJECTS", "")
    assert chat_changes.start([object()]) is None
