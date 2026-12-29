"""The Jira tracker (pm.adapters.jira_tracker) against a simulated Jira Cloud. Nothing here reaches a real Jira."""

from __future__ import annotations

import json
import re
import threading
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from pm.adapters import tracker_factory
from pm.adapters.jira_tracker import (
    DEFAULT_STATUS_MAP_PATH,
    NO_SPRINT,
    SPRINT_SCHEMA,
    JiraError,
    JiraTracker,
    JiraTrackerSettings,
    StatusMap,
    TrackerReadOnlyError,
    adf_text,
    parse_jira_time,
)
from pm.adapters.tracker import (
    ItemFilter,
    ItemNotFoundError,
    Tracker,
    TrackerItem,
    TrackerMock,
)
from pm.approval.tracker_apply import plan_writes
from pm.seed.build import CANONICAL_STATUSES
from pm.state.snapshot import UNMAPPED, normalize_item

BASE = "https://dt3.example.invalid"
SPRINT_FIELD = "customfield_10020"
TABLE = {
    "backlog": ["To Do", "Backlog"],
    "in_progress": ["In Progress"],
    "in_review": ["In Review", "Code Review"],
    "blocked": ["Blocked"],
    "done": ["Done", "Closed"],
}


def stamp(day, hhmm="10:00", offset="+0530"):
    return f"2026-10-{day:02d}T{hhmm}:00.000{offset}"


def move(when, before, after):
    return {"created": when, "items": [{"field": "status", "fromString": before, "toString": after}]}


def issue(key, status="To Do", title="A thing", assignee=None, created=None, sprints=None, histories=(), total=None, category="new", assignee_name=None):
    return {
        "key": key,
        "fields": {
            "summary": title,
            "status": {"name": status, "statusCategory": {"key": category}},
            "assignee": ({"accountId": assignee, **({"displayName": assignee_name} if assignee_name else {})}) if assignee else None,
            "created": created or stamp(1),
            "project": {"key": key.split("-")[0]},
            SPRINT_FIELD: sprints,
        },
        "changelog": {"histories": list(histories), "total": total if total is not None else len(histories)},
    }


def sprint(sid, state="active", name=None, start="2026-10-05T09:00:00.000+0530", end="2026-10-18T17:00:00.000+0530"):
    return {"id": sid, "name": name or f"Sprint {sid}", "state": state, "startDate": start, "endDate": end}


class FakeJira:
    def __init__(self, issues, *, sprint_field=True, boards=None, board_sprints=None, people=None, comments=None, extra_history=None, page=100, fail=None, projects=None):
        self.issues = list(issues)
        self.projects = projects if projects is not None else ["RSA"]
        self.sprint_field = sprint_field
        self.boards = boards if boards is not None else [{"id": 1}]
        self.board_sprints = board_sprints or {}
        self.people = people or []
        self.comments = comments or {}
        self.extra_history = extra_history or {}
        self.page = page
        self.fail = fail or {}  # path fragment -> list of statuses to answer with, in order
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        for fragment, statuses in self.fail.items():
            if fragment in path and statuses:
                return httpx.Response(statuses.pop(0), json={"errorMessages": ["no"]})
        params = request.url.params
        if path == "/rest/api/3/project/search":
            start = int(params.get("startAt", 0))
            chunk = self.projects[start : start + 2]  # a small page, to prove paging
            return httpx.Response(200, json={"values": [{"key": k} for k in chunk], "isLast": start + 2 >= len(self.projects)})
        if path == "/rest/api/3/field":
            fields = [{"id": "summary", "schema": {"type": "string"}}]
            if self.sprint_field:
                fields.append({"id": SPRINT_FIELD, "name": "Sprint", "schema": {"custom": SPRINT_SCHEMA}})
            return httpx.Response(200, json=fields)
        if path == "/rest/api/3/search/jql":
            start = int(params.get("nextPageToken", 0))
            chunk = self.issues[start : start + self.page]
            more = start + self.page < len(self.issues)
            body = {"issues": chunk, "isLast": not more}
            if more:
                body["nextPageToken"] = str(start + self.page)
            return httpx.Response(200, json=body)
        match = re.match(r"^/rest/api/3/issue/([A-Z]+-\d+)(/changelog|/comment)?$", path)
        if match:
            key, tail = match.group(1), match.group(2)
            found = next((i for i in self.issues if i["key"] == key), None)
            if found is None:
                return httpx.Response(404, json={})
            if tail == "/changelog":
                values = self.extra_history.get(key, found["changelog"]["histories"])
                return httpx.Response(200, json={"values": values, "isLast": True})
            if tail == "/comment" and request.method == "POST":
                made = {"id": "900", "author": {"accountId": "me"}, "created": stamp(9), "body": json.loads(request.content)["body"]}
                self.comments.setdefault(key, []).append(made)
                return httpx.Response(201, json=made)
            if tail == "/comment":
                comments = self.comments.get(key, [])
                start = int(params.get("startAt", 0))
                chunk = comments[start : start + 2]  # a small page, to prove paging
                return httpx.Response(200, json={"comments": chunk, "total": len(comments), "startAt": start})
            return httpx.Response(200, json=found)
        if path == "/rest/agile/1.0/board":
            return httpx.Response(200, json={"values": self.boards, "isLast": True}) if self.boards is not None else httpx.Response(404)
        match = re.match(r"^/rest/agile/1\.0/board/(\d+)/sprint$", path)
        if match:
            result = self.board_sprints.get(int(match.group(1)))
            if result is None:
                return httpx.Response(400, json={"errorMessages": ["The board does not support sprints"]})
            return httpx.Response(200, json={"values": result, "isLast": True})
        if path == "/rest/api/3/user/assignable/multiProjectSearch":
            return httpx.Response(200, json=self.people if int(params.get("startAt", 0)) == 0 else [])
        return httpx.Response(404, json={})


def settings(**kw):
    return JiraTrackerSettings(base_url=BASE, email="me@example.invalid", token="super-secret-token", projects=("RSA",), status_map=StatusMap(TABLE), timezone="Asia/Colombo", **kw)


def tracker(fake, *, clock=None, **kw):
    return JiraTracker(settings(**kw), transport=httpx.MockTransport(fake), sleep=lambda s: None, clock=clock or (lambda: 0.0))


# ---- statuses (PM-31)


@pytest.mark.parametrize(
    ("jira", "p2"),
    [("To Do", "backlog"), ("Backlog", "backlog"), ("In Progress", "in_progress"), ("Code Review", "in_review"), ("Blocked", "blocked"), ("Done", "done"), ("Closed", "done")],
)
def test_a_listed_jira_status_becomes_one_of_p2s_five(jira, p2):
    assert StatusMap(TABLE).apply(jira) == p2
    assert p2 in CANONICAL_STATUSES


def test_matching_ignores_case_and_spaces_and_nothing_else():
    table = StatusMap(TABLE)
    assert table.apply("  in progress ") == "in_progress" and table.apply("DONE") == "done"
    assert table.apply("In-Progress") == "In-Progress"  # a different spelling is a different status


def test_a_status_the_table_does_not_list_is_passed_on_exactly_as_jira_spells_it():
    assert StatusMap(TABLE).apply("Waiting on vendor") == "Waiting on vendor"
    assert not StatusMap(TABLE).is_mapped("Waiting on vendor")


def test_an_unlisted_status_is_shown_as_unmapped_with_its_raw_value_and_never_filed_under_a_neighbour():
    fake = FakeJira([issue("RSA-1", status="Waiting on vendor", category="done")])  # jira's own category says done; that is not used to guess
    item = tracker(fake).get_item("RSA-1")
    assert item.status == "Waiting on vendor"
    normalised = normalize_item(item)
    assert normalised.status == UNMAPPED and normalised.raw_status == "Waiting on vendor"


def test_a_name_listed_under_two_statuses_is_refused():
    with pytest.raises(JiraError, match="both backlog and done"):
        StatusMap({"backlog": ["Open"], "done": ["open"]})


def test_a_status_that_is_not_one_of_p2s_five_is_refused_in_the_table():
    with pytest.raises(JiraError, match="not one of P2's statuses"):
        StatusMap({"finished": ["Done"]})


def test_the_default_table_loads_and_names_each_of_the_five():
    table = StatusMap.from_file(DEFAULT_STATUS_MAP_PATH)
    assert {table.apply(n) for n in ("To Do", "In Progress", "In Review", "Blocked", "Done")} == CANONICAL_STATUSES


def test_dt3s_decided_mapping_is_in_the_default_table():
    """Decided 2026-10-26 and 2026-10-27: In Discovery is in progress, Testing is in review, Parked is blocked, and Idea, In Analysis, Drafted, In Refinement and Ready are backlog."""
    table = StatusMap.from_file(DEFAULT_STATUS_MAP_PATH)
    assert (table.apply("In Discovery"), table.apply("Testing"), table.apply("Parked")) == ("in_progress", "in_review", "blocked")
    for before_work in ("Idea", "In Analysis", "Drafted", "In Refinement", "Ready", "To Do"):
        assert table.apply(before_work) == "backlog"
    assert not table.is_mapped("Waiting on vendor") and table.apply("Waiting on vendor") == "Waiting on vendor"


def test_a_table_file_without_a_statuses_section_is_refused(tmp_path):
    path = tmp_path / "map.yaml"
    path.write_text("nope: 1\n")
    with pytest.raises(JiraError, match="statuses"):
        StatusMap.from_file(path)


# ---- items


def test_an_issue_becomes_a_tracker_item():
    fake = FakeJira([issue("RSA-1", status="In Progress", title="  Wire the API  ", assignee="acc-1", created=stamp(20, "23:30", "-0400"), sprints=[sprint(7)])])
    item = tracker(fake).get_item("RSA-1")
    assert (item.id, item.title, item.status, item.assignee_id, item.sprint_id, item.blocked_since, item.source_message_id) == ("RSA-1", "Wire the API", "in_progress", "acc-1", "7", None, None)
    assert item.created_at == "2026-10-21"  # 23:30 on the 20th in New York is the 21st in Colombo, the project's day


def test_an_unassigned_issue_has_no_assignee():
    assert tracker(FakeJira([issue("RSA-1")])).get_item("RSA-1").assignee_id is None


def test_a_jira_without_a_sprint_field_puts_every_item_in_the_sprint_none():
    fake = FakeJira([issue("RSA-1")], sprint_field=False)
    assert tracker(fake).get_item("RSA-1").sprint_id == NO_SPRINT


def test_an_issue_in_no_sprint_is_in_the_sprint_none():
    assert tracker(FakeJira([issue("RSA-1", sprints=None), issue("RSA-2", sprints=[])])).list_items()[1].sprint_id == NO_SPRINT


def test_a_carried_over_issue_takes_its_active_sprint_else_its_future_one_else_the_latest_closed():
    fake = FakeJira(
        [
            issue("RSA-1", sprints=[sprint(5, "closed"), sprint(6, "active")]),
            issue("RSA-2", sprints=[sprint(5, "closed"), sprint(9, "future")]),
            issue("RSA-3", sprints=[sprint(4, "closed"), sprint(10, "closed"), sprint(5, "closed")]),
        ]
    )
    assert [i.sprint_id for i in tracker(fake).list_items()] == ["6", "9", "10"]


def test_every_page_of_issues_is_read():
    fake = FakeJira([issue(f"RSA-{n}") for n in range(1, 8)], page=3)
    assert [i.id for i in tracker(fake).list_items()] == [f"RSA-{n}" for n in range(1, 8)]


def test_too_many_issues_is_refused_rather_than_cut_short():
    fake = FakeJira([issue(f"RSA-{n}") for n in range(1, 6)])
    with pytest.raises(JiraError, match="more than 3 issues"):
        tracker(fake, max_issues=3).list_items()


def test_the_search_is_for_the_configured_projects_only():
    fake = FakeJira([issue("RSA-1")])
    JiraTracker(JiraTrackerSettings(base_url=BASE, email="e", token="t", projects=("RSA", "BA"), status_map=StatusMap(TABLE)), transport=httpx.MockTransport(fake), sleep=lambda s: None).list_items()
    search = next(r for r in fake.requests if r.url.path == "/rest/api/3/search/jql")
    assert search.url.params["jql"].startswith("project in (RSA, BA)")


# ---- filters


def filter_fake():
    return FakeJira(
        [
            issue("RSA-1", "In Progress", assignee="a", sprints=[sprint(1)]),
            issue("RSA-2", "In Progress", assignee="b", sprints=[sprint(1)]),
            issue("RSA-3", "Done", assignee="a", sprints=[sprint(2, "closed")]),
            issue("RSA-4", "To Do", sprints=[sprint(1)]),
        ]
    )


@pytest.mark.parametrize(
    ("item_filter", "expected"),
    [
        (None, ["RSA-1", "RSA-2", "RSA-3", "RSA-4"]),
        (ItemFilter(sprint_id="1"), ["RSA-1", "RSA-2", "RSA-4"]),
        (ItemFilter(assignee_id="a"), ["RSA-1", "RSA-3"]),
        (ItemFilter(status="in_progress"), ["RSA-1", "RSA-2"]),
        (ItemFilter(unassigned_only=True), ["RSA-4"]),
        (ItemFilter(sprint_id="1", assignee_id="a", status="in_progress"), ["RSA-1"]),
        (ItemFilter(status="nonsense"), []),
    ],
)
def test_filters_are_anded_and_an_unset_one_matches_everything(item_filter, expected):
    assert [i.id for i in tracker(filter_fake()).list_items(item_filter)] == expected


def test_an_unmapped_status_can_be_asked_for_by_its_raw_spelling():
    fake = FakeJira([issue("RSA-1", "Waiting on vendor"), issue("RSA-2", "Done")])
    assert [i.id for i in tracker(fake).list_items(ItemFilter(status="Waiting on vendor"))] == ["RSA-1"]


# ---- history and blocked_since


def test_the_status_history_is_mapped_like_the_current_status_ordered_and_in_utc():
    histories = [move(stamp(5, "11:00"), "In Progress", "Code Review"), move(stamp(3, "09:00"), "To Do", "In Progress"), move(stamp(6, "10:00"), "Code Review", "Waiting on vendor")]
    moves = tracker(FakeJira([issue("RSA-1", "Waiting on vendor", histories=histories)])).list_transitions("RSA-1")
    assert [(m.from_status, m.to_status) for m in moves] == [("backlog", "in_progress"), ("in_progress", "in_review"), ("in_review", "Waiting on vendor")]
    assert moves[0].changed_at == "2026-10-03T03:30:00+00:00"


def test_only_status_changes_are_transitions():
    histories = [{"created": stamp(3), "items": [{"field": "assignee", "fromString": "a", "toString": "b"}, {"field": "status", "fromString": "To Do", "toString": "Done"}]}]
    assert len(tracker(FakeJira([issue("RSA-1", "Done", histories=histories)])).list_transitions("RSA-1")) == 1


def test_an_issue_that_never_changed_status_has_no_transitions_and_is_not_an_error():
    assert tracker(FakeJira([issue("RSA-1")])).list_transitions("RSA-1") == []


def test_a_long_history_is_read_in_full_when_the_search_returned_only_part_of_it():
    shown = [move(stamp(3), "To Do", "In Progress")]
    full = [move(stamp(2), "Backlog", "To Do"), *shown, move(stamp(4), "In Progress", "Done")]
    fake = FakeJira([issue("RSA-1", "Done", histories=shown, total=3)], extra_history={"RSA-1": full})
    assert len(tracker(fake).list_transitions("RSA-1")) == 3


def test_blocked_since_is_the_day_of_the_latest_move_into_blocked_in_the_projects_timezone():
    histories = [move(stamp(3), "To Do", "Blocked"), move(stamp(4), "Blocked", "In Progress"), move(stamp(8, "23:30", "-0400"), "In Progress", "Blocked")]
    assert tracker(FakeJira([issue("RSA-1", "Blocked", histories=histories)])).get_item("RSA-1").blocked_since == "2026-10-09"


def test_an_item_created_blocked_is_blocked_since_it_was_created():
    assert tracker(FakeJira([issue("RSA-1", "Blocked", created=stamp(2))])).get_item("RSA-1").blocked_since == "2026-10-02"


def test_an_item_that_is_not_blocked_now_has_no_blocked_since():
    histories = [move(stamp(3), "To Do", "Blocked"), move(stamp(4), "Blocked", "In Progress")]
    assert tracker(FakeJira([issue("RSA-1", "In Progress", histories=histories)])).get_item("RSA-1").blocked_since is None


# ---- one item, comments


def test_an_unknown_item_is_item_not_found():
    with pytest.raises(ItemNotFoundError):
        tracker(FakeJira([issue("RSA-1")])).get_item("RSA-99")


def test_an_issue_outside_the_loaded_list_is_still_found_directly():
    fake = FakeJira([issue("RSA-1")])
    t = tracker(fake)
    t.list_items()
    fake.issues.append(issue("BA-5", "Done"))
    assert t.get_item("BA-5").status == "done"


def comment(cid, text, when, who="acc-9"):
    return {"id": str(cid), "author": {"accountId": who}, "created": when, "body": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": text}]}]}}


def test_comments_come_oldest_first_with_their_text_author_and_numeric_id_across_pages():
    cs = [comment(30, "third", stamp(5)), comment(10, "first", stamp(3)), comment(20, "second\nline", stamp(4)), comment(40, "fourth", stamp(6))]
    got = tracker(FakeJira([issue("RSA-1")], comments={"RSA-1": cs})).list_comments("RSA-1")
    assert [(c.id, c.body, c.author_id) for c in got] == [(10, "first", "acc-9"), (20, "second\nline", "acc-9"), (30, "third", "acc-9"), (40, "fourth", "acc-9")]
    assert got[0].item_id == "RSA-1" and got[0].tags == [] and got[0].created_at == "2026-10-03T04:30:00+00:00"


def test_an_item_with_no_comments_has_an_empty_list():
    assert tracker(FakeJira([issue("RSA-1")])).list_comments("RSA-1") == []


def test_comments_on_an_unknown_item_are_item_not_found():
    with pytest.raises(ItemNotFoundError):
        tracker(FakeJira([issue("RSA-1")])).list_comments("RSA-99")


def test_rich_text_is_flattened_and_anything_unknown_adds_no_text():
    body = {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "a"}, {"type": "mention", "attrs": {"id": "x"}}, {"type": "text", "text": "b"}]}, {"type": "heading", "content": [{"type": "text", "text": "h"}]}]}
    assert adf_text(body) == "ab\nh\n"
    assert adf_text(None) == "" and adf_text("plain") == "plain"


# ---- sprints and people


def test_sprints_from_every_board_are_listed_once_with_their_dates_in_the_projects_timezone():
    boards = [{"id": 1}, {"id": 2}]
    fake = FakeJira([issue("RSA-1")], boards=boards, board_sprints={1: [sprint(7), sprint(8, "closed")], 2: [sprint(7), sprint(9, "future")]})
    got = tracker(fake).list_sprints()
    assert [(s.id, s.display_name, s.start_date, s.end_date) for s in got] == [("7", "Sprint 7", "2026-10-05", "2026-10-18"), ("8", "Sprint 8", "2026-10-05", "2026-10-18"), ("9", "Sprint 9", "2026-10-05", "2026-10-18")]


def test_a_sprint_without_dates_is_not_listed_because_p2s_sprint_needs_both():
    undated = {"id": 3, "name": "Soon", "state": "future"}
    assert tracker(FakeJira([issue("RSA-1")], board_sprints={1: [undated, sprint(7)]})).list_sprints()[0].id == "7"


def test_a_board_that_cannot_have_sprints_is_skipped():
    fake = FakeJira([issue("RSA-1")], boards=[{"id": 1}, {"id": 2}], board_sprints={2: [sprint(7)]})  # board 1 answers 400
    assert [s.id for s in tracker(fake).list_sprints()] == ["7"]


def test_a_jira_without_the_agile_api_has_no_sprints():
    assert tracker(FakeJira([issue("RSA-1")], boards=None)).list_sprints() == []


def test_the_roster_is_the_people_who_can_be_assigned_sorted_by_id_without_apps_or_inactive_accounts():
    people = [
        {"accountId": "b", "displayName": "Bob", "accountType": "atlassian", "active": True},
        {"accountId": "a", "displayName": "Ann", "accountType": "atlassian", "active": True},
        {"accountId": "app", "displayName": "Automation", "accountType": "app", "active": True},
        {"accountId": "gone", "displayName": "Left", "accountType": "atlassian", "active": False},
    ]
    assert [(p.id, p.display_name) for p in tracker(FakeJira([issue("RSA-1")], people=people)).list_assignees()] == [("a", "Ann"), ("b", "Bob")]


# ---- read-only


def test_nothing_can_be_written_to_jira():
    t = tracker(FakeJira([issue("RSA-1")]))
    with pytest.raises(TrackerReadOnlyError, match="not added to Jira"):
        t.add_comment("RSA-1", "hi")
    with pytest.raises(TrackerReadOnlyError, match="not created in Jira"):
        t.create_item(TrackerItem(id="RSA-9", title="x", status="backlog", sprint_id="1", created_at="2026-10-01"))
    with pytest.raises(TrackerReadOnlyError, match="not moved in Jira"):
        t.transition("RSA-1", "done")


def test_every_request_it_ever_makes_is_a_get():
    fake = FakeJira([issue("RSA-1", sprints=[sprint(7)])], board_sprints={1: [sprint(7)]}, people=[{"accountId": "a", "displayName": "Ann"}], comments={"RSA-1": [comment(1, "x", stamp(2))]})
    t = tracker(fake)
    t.list_items(), t.get_item("RSA-1"), t.list_comments("RSA-1"), t.list_transitions("RSA-1"), t.list_sprints(), t.list_assignees()
    assert fake.requests and {r.method for r in fake.requests} == {"GET"}


def test_it_is_a_tracker():
    assert isinstance(tracker(FakeJira([])), Tracker)


# ---- failures


def test_a_refused_login_says_what_to_check():
    with pytest.raises(JiraError, match="rejected the credentials"):
        tracker(FakeJira([issue("RSA-1")], fail={"/search/jql": [401]})).list_items()


def test_a_forbidden_answer_is_reported():
    with pytest.raises(JiraError, match="HTTP 403"):
        tracker(FakeJira([issue("RSA-1")], fail={"/search/jql": [403]})).list_items()


def test_a_missing_project_is_a_jira_error_and_not_an_empty_tracker():
    with pytest.raises(JiraError, match="HTTP 404"):
        tracker(FakeJira([issue("RSA-1")], fail={"/search/jql": [404]})).list_items()


def test_a_busy_jira_is_retried_and_then_answers():
    fake = FakeJira([issue("RSA-1")], fail={"/search/jql": [429, 503]})
    assert [i.id for i in tracker(fake).list_items()] == ["RSA-1"]


def test_a_jira_that_stays_busy_is_a_failure_not_an_empty_list():
    with pytest.raises(JiraError):
        tracker(FakeJira([issue("RSA-1")], fail={"/search/jql": [503, 503, 503]})).list_items()


def test_a_network_failure_is_a_jira_error():
    def down(request):
        raise httpx.ConnectError("no route")

    with pytest.raises(JiraError, match="could not reach Jira"):
        JiraTracker(settings(), transport=httpx.MockTransport(down), sleep=lambda s: None).list_items()


def test_no_error_ever_carries_the_token():
    for status in (401, 403, 404, 500):
        with pytest.raises(JiraError) as caught:
            tracker(FakeJira([issue("RSA-1")], fail={"/search/jql": [status, status, status]})).list_items()
        assert "super-secret-token" not in str(caught.value)
    assert "super-secret-token" not in repr(settings())


# ---- the short cache


def test_jira_is_not_asked_again_inside_the_cache_time_and_is_after_it():
    fake = FakeJira([issue("RSA-1")])
    now = {"t": 0.0}
    t = tracker(fake, clock=lambda: now["t"], cache_seconds=60)
    t.list_items(), t.list_items(), t.get_item("RSA-1")
    assert sum(r.url.path == "/rest/api/3/search/jql" for r in fake.requests) == 1
    now["t"] = 61.0
    t.list_items()
    assert sum(r.url.path == "/rest/api/3/search/jql" for r in fake.requests) == 2


# ---- settings and the factory


ENV = {"JIRA_BASE_URL": f"{BASE}/", "JIRA_EMAIL": "me@example.invalid", "JIRA_API_TOKEN": "tok", "PM_JIRA_PROJECTS": "RSA, BA"}


def test_settings_come_from_the_environment():
    s = JiraTrackerSettings.from_env(ENV)
    assert (s.base_url, s.email, s.projects, s.timezone) == (BASE, "me@example.invalid", ("RSA", "BA"), "Asia/Colombo")


def test_missing_settings_are_named():
    with pytest.raises(JiraError, match="JIRA_API_TOKEN, PM_JIRA_PROJECTS"):
        JiraTrackerSettings.from_env({"JIRA_BASE_URL": BASE, "JIRA_EMAIL": "e"})


def test_a_different_status_table_can_be_named(tmp_path):
    path = tmp_path / "map.yaml"
    path.write_text("statuses:\n  done: [Shipped]\n")
    assert JiraTrackerSettings.from_env({**ENV, "PM_JIRA_STATUS_MAP": str(path)}).status_map.apply("Shipped") == "done"


def test_the_default_tracker_is_the_mock(monkeypatch, tmp_path):
    monkeypatch.delenv("PM_TRACKER", raising=False)
    assert isinstance(tracker_factory.get_tracker(db_path=tmp_path / "x.db"), TrackerMock)


def test_pm_tracker_jira_gives_one_shared_jira_tracker(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PM_TRACKER", "jira")
    tracker_factory.reset_tracker_cache()
    try:
        first, second = tracker_factory.get_tracker(), tracker_factory.get_tracker()
        assert isinstance(first, JiraTracker) and first is second
    finally:
        tracker_factory.reset_tracker_cache()


def test_pm_tracker_jira_without_its_settings_fails_loudly(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PM_TRACKER", "jira")
    tracker_factory.reset_tracker_cache()
    with pytest.raises(JiraError, match="JIRA_BASE_URL"):
        tracker_factory.get_tracker()


def test_an_unknown_tracker_name_is_refused(monkeypatch):
    monkeypatch.setenv("PM_TRACKER", "trello")
    with pytest.raises(ValueError, match="mock, jira or azure_devops"):
        tracker_factory.get_tracker()


def test_the_snapshot_reads_the_tracker_the_factory_gives(monkeypatch, seeded_db_path):
    """The whole point of the factory: a snapshot built with PM_TRACKER=jira holds Jira's items, with an unlisted status as UNMAPPED."""
    from pm.state.snapshot import build_current_snapshot

    fake = FakeJira([issue("RSA-1", "In Progress", assignee="acc-1", sprints=[sprint(7)]), issue("RSA-2", "Waiting on vendor")], board_sprints={1: [sprint(7)]}, people=[{"accountId": "acc-1", "displayName": "Ann"}])
    monkeypatch.setenv("PM_TRACKER", "jira")
    monkeypatch.setitem(tracker_factory._built, "jira", tracker(fake))
    snapshot = build_current_snapshot(db_path=seeded_db_path)
    assert {i.id: (i.status, i.raw_status) for i in snapshot.items} == {"RSA-1": ("in_progress", "in_progress"), "RSA-2": (UNMAPPED, "Waiting on vendor")}


def test_nothing_in_the_production_code_builds_the_mock_tracker_directly():
    """A reader that built TrackerMock itself would ignore PM_TRACKER. Only the adapter, the factory and the eval harness (which tests the mock) may."""
    root = Path(__file__).resolve().parents[2] / "src" / "pm"
    offenders = [
        str(p.relative_to(root))
        for p in root.rglob("*.py")
        if p.name not in ("tracker.py", "tracker_factory.py") and "eval" not in p.relative_to(root).parts and "TrackerMock(" in p.read_text(encoding="utf-8")
    ]
    assert offenders == []


def test_jira_times_with_and_without_a_colon_in_the_offset_parse_alike():
    assert parse_jira_time("2026-10-22T13:45:00.000+0530") == parse_jira_time("2026-10-22T13:45:00.000+05:30") == parse_jira_time("2026-10-22T08:15:00Z")


# ---- the check script and the list of statuses in use


def test_the_statuses_in_use_are_counted_by_the_name_jira_gives_them_most_common_first():
    fake = FakeJira([issue("RSA-1", "Done"), issue("RSA-2", "In Discovery"), issue("RSA-3", "In Discovery"), issue("RSA-4", "To Do")])
    assert tracker(fake).status_names_in_use() == {"In Discovery": 2, "Done": 1, "To Do": 1}


def _script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_jira_tracker", Path(__file__).resolve().parents[2] / "scripts" / "check_jira_tracker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_answers_help_without_reading_anything(capsys):
    with pytest.raises(SystemExit) as stop:
        _script().main(["--help"])
    assert stop.value.code == 0 and "Read-only check" in capsys.readouterr().out


def test_the_script_names_what_is_missing_and_prints_no_secret(capsys, monkeypatch, tmp_path):
    for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "PM_JIRA_PROJECTS"):
        monkeypatch.delenv(name, raising=False)
    assert _script().main(["--env-file", str(tmp_path / "none.env")]) == 1
    out = capsys.readouterr().out
    assert "FAILED, nothing read" in out and "JIRA_API_TOKEN" in out


def test_the_script_reports_items_statuses_and_which_statuses_the_table_does_not_map(capsys, monkeypatch, tmp_path):
    env = tmp_path / "jira.env"
    env.write_text(f"JIRA_BASE_URL={BASE}\nJIRA_EMAIL=me@example.invalid\nJIRA_API_TOKEN=super-secret-token\nPM_JIRA_PROJECTS=RSA\n")
    for name in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "PM_JIRA_PROJECTS"):
        monkeypatch.delenv(name, raising=False)
    script = _script()
    fake = FakeJira([issue("RSA-1", "Done", sprints=[sprint(7)]), issue("RSA-2", "Waiting on vendor", histories=[move(stamp(3), "To Do", "Waiting on vendor")])], board_sprints={1: [sprint(7)]}, people=[{"accountId": "a", "displayName": "Ann"}])
    monkeypatch.setattr(script, "JiraTracker", lambda s: JiraTracker(s, transport=httpx.MockTransport(fake), sleep=lambda x: None))
    assert script.main(["--env-file", str(env)]) == 0
    out = capsys.readouterr().out
    assert "2 items, 1 sprints, 1 people" in out
    assert "'Done'" in out and "-> done" in out
    assert "'Waiting on vendor'" in out and "UNMAPPED" in out and "1 of 2 items are in a status the table does not map" in out
    assert "backlog -> Waiting on vendor" in out and "super-secret-token" not in out  # the history uses the mapped word for To Do, and the raw one for the unmapped status


# ---- pinned after a mutation check found these unpinned


def test_an_issue_in_both_an_active_and_a_future_sprint_belongs_to_the_active_one():
    fake = FakeJira([issue("RSA-1", sprints=[sprint(9, "future"), sprint(6, "active")])])
    assert tracker(fake).get_item("RSA-1").sprint_id == "6"


def test_jira_is_asked_again_at_the_moment_the_cache_time_is_up():
    fake = FakeJira([issue("RSA-1")])
    now = {"t": 0.0}
    t = tracker(fake, clock=lambda: now["t"], cache_seconds=60)
    t.list_items()
    now["t"] = 59.9
    t.list_items()
    assert sum(r.url.path == "/rest/api/3/search/jql" for r in fake.requests) == 1
    now["t"] = 60.0
    t.list_items()
    assert sum(r.url.path == "/rest/api/3/search/jql" for r in fake.requests) == 2


# ---- every project the account can see (PM_JIRA_PROJECTS=*)


def all_projects_tracker(fake, **kw):
    return JiraTracker(JiraTrackerSettings(base_url=BASE, email="e", token="t", projects=("*",), status_map=StatusMap(TABLE), **kw), transport=httpx.MockTransport(fake), sleep=lambda x: None, clock=lambda: 0.0)


def test_a_star_means_every_project_the_account_can_browse_across_all_pages_sorted():
    fake = FakeJira([issue("RSA-1")], projects=["VIZ", "BA", "RSA", "CNP", "JDP"])
    assert all_projects_tracker(fake).project_keys() == ("BA", "CNP", "JDP", "RSA", "VIZ")


def test_the_search_the_sprints_and_the_roster_use_every_discovered_project():
    fake = FakeJira([issue("RSA-1")], projects=["RSA", "BA", "VIZ"], board_sprints={1: [sprint(7)]}, people=[{"accountId": "a", "displayName": "Ann"}])
    t = all_projects_tracker(fake)
    t.list_items(), t.list_sprints(), t.list_assignees()
    search = next(r for r in fake.requests if r.url.path == "/rest/api/3/search/jql")
    assert search.url.params["jql"].startswith("project in (BA, RSA, VIZ)")
    assert sorted({r.url.params["projectKeyOrId"] for r in fake.requests if r.url.path == "/rest/agile/1.0/board"}) == ["BA", "RSA", "VIZ"]
    people = next(r for r in fake.requests if r.url.path == "/rest/api/3/user/assignable/multiProjectSearch")
    assert people.url.params["projectKeys"] == "BA,RSA,VIZ"


def test_the_project_list_is_looked_up_again_after_the_cache_time_so_a_new_project_is_picked_up():
    fake = FakeJira([issue("RSA-1")], projects=["RSA"])
    now = {"t": 0.0}
    t = JiraTracker(JiraTrackerSettings(base_url=BASE, email="e", token="t", projects=("*",), status_map=StatusMap(TABLE), cache_seconds=60), transport=httpx.MockTransport(fake), sleep=lambda x: None, clock=lambda: now["t"])
    assert t.project_keys() == ("RSA",)
    fake.projects.append("NEW")
    assert t.project_keys() == ("RSA",)  # inside the cache time
    now["t"] = 61.0
    assert t.project_keys() == ("NEW", "RSA")


def test_a_named_list_is_used_as_given_and_jira_is_not_asked_which_projects_exist():
    fake = FakeJira([issue("RSA-1")])
    assert tracker(fake).project_keys() == ("RSA",)
    assert not any(r.url.path == "/rest/api/3/project/search" for r in fake.requests)


def test_an_account_that_can_browse_no_project_is_an_error_not_an_empty_tracker():
    with pytest.raises(JiraError, match="can browse no projects"):
        all_projects_tracker(FakeJira([], projects=[])).list_items()


def test_a_star_cannot_be_mixed_with_project_keys():
    with pytest.raises(JiraError, match="cannot be combined"):
        JiraTrackerSettings.from_env({**ENV, "PM_JIRA_PROJECTS": "*, RSA"})
    assert JiraTrackerSettings.from_env({**ENV, "PM_JIRA_PROJECTS": "*"}).projects == ("*",)


# ---- asking about one item does not read the whole project


def test_asking_about_one_item_reads_that_issue_only_and_not_every_issue_in_the_project():
    fake = FakeJira([issue(f"RSA-{n}") for n in range(1, 6)])
    t = tracker(fake)
    t.get_item("RSA-3")
    paths = [r.url.path for r in fake.requests]
    assert "/rest/api/3/search/jql" not in paths and "/rest/api/3/issue/RSA-3" in paths


def test_a_second_question_about_the_same_item_inside_the_cache_time_does_not_ask_jira_again():
    fake = FakeJira([issue("RSA-1", histories=[move(stamp(3), "To Do", "Done")])])
    t = tracker(fake)
    t.get_item("RSA-1"), t.list_transitions("RSA-1"), t.get_item("RSA-1")
    assert sum(r.url.path == "/rest/api/3/issue/RSA-1" for r in fake.requests) == 1


def test_a_single_item_is_read_again_after_the_cache_time():
    fake = FakeJira([issue("RSA-1")])
    now = {"t": 0.0}
    t = tracker(fake, clock=lambda: now["t"], cache_seconds=60)
    t.get_item("RSA-1")
    now["t"] = 60.0
    t.get_item("RSA-1")
    assert sum(r.url.path == "/rest/api/3/issue/RSA-1" for r in fake.requests) == 2


def test_a_whole_project_read_that_has_gone_stale_is_not_used_to_answer_about_one_item():
    fake = FakeJira([issue("RSA-1", "To Do")])
    now = {"t": 0.0}
    t = tracker(fake, clock=lambda: now["t"], cache_seconds=60)
    assert t.list_items()[0].status == "backlog"
    fake.issues[0] = issue("RSA-1", "Done")  # it changed in Jira after the read
    assert t.get_item("RSA-1").status == "backlog"  # inside the cache time: the earlier read is still used
    now["t"] = 61.0
    assert t.get_item("RSA-1").status == "done"  # after it: asked again


# ---- Jira's own status names travel with P2's words


def test_jiras_own_status_names_travel_with_an_item_and_with_each_move_of_its_history():
    histories = [move(stamp(3), "To Do", "Code Review"), move(stamp(5), "Code Review", "Closed")]
    t = tracker(FakeJira([issue("RSA-1", "Closed", histories=histories)]))
    item = t.get_item("RSA-1")
    assert (item.status, item.status_label) == ("done", "Closed")  # P2's word, and Jira's
    moves = t.list_transitions("RSA-1")
    assert [(m.from_label, m.to_label) for m in moves] == [("To Do", "Code Review"), ("Code Review", "Closed")]
    assert [(m.from_status, m.to_status) for m in moves] == [("backlog", "in_review"), ("in_review", "done")]


def test_an_unlisted_status_has_the_same_name_as_its_label():
    item = tracker(FakeJira([issue("RSA-1", "Waiting on vendor")])).get_item("RSA-1")
    assert item.status == item.status_label == "Waiting on vendor"


# ---- the roster names every person who owns an item


def test_a_person_who_owns_an_item_but_is_not_assignable_is_on_the_roster_with_the_name_jira_shows_on_the_item():
    fake = FakeJira([issue("RSA-1", assignee="gone-1", assignee_name="Former Colleague"), issue("RSA-2", assignee="a", assignee_name="Ann")], people=[{"accountId": "a", "displayName": "Ann"}])
    assert [(p.id, p.display_name) for p in tracker(fake).list_assignees()] == [("a", "Ann"), ("gone-1", "Former Colleague")]


def test_an_assignable_person_who_owns_nothing_is_still_on_the_roster():
    fake = FakeJira([issue("RSA-1", assignee="a", assignee_name="Ann")], people=[{"accountId": "a", "displayName": "Ann"}, {"accountId": "b", "displayName": "Bob"}])
    assert [p.id for p in tracker(fake).list_assignees()] == ["a", "b"]


def test_a_person_in_both_lists_is_named_as_the_assignable_list_names_them_once():
    fake = FakeJira([issue("RSA-1", assignee="a", assignee_name="Old Name"), issue("RSA-2", assignee="a", assignee_name="Old Name")], people=[{"accountId": "a", "displayName": "New Name"}])
    assert [(p.id, p.display_name) for p in tracker(fake).list_assignees()] == [("a", "New Name")]


def test_an_owner_jira_gives_no_name_for_is_not_invented_a_name():
    fake = FakeJira([issue("RSA-1", assignee="nameless")], people=[])
    assert tracker(fake).list_assignees() == []


def test_an_app_or_inactive_account_that_is_not_assignable_but_owns_an_item_is_still_named_by_the_item():
    fake = FakeJira([issue("RSA-1", assignee="bot", assignee_name="Automation")], people=[{"accountId": "bot", "displayName": "Automation", "accountType": "app", "active": True}])
    assert [(p.id, p.display_name) for p in tracker(fake).list_assignees()] == [("bot", "Automation")]


def test_names_come_from_the_latest_read_not_from_people_who_used_to_own_something():
    fake = FakeJira([issue("RSA-1", assignee="a", assignee_name="Ann")])
    now = {"t": 0.0}
    t = tracker(fake, clock=lambda: now["t"], cache_seconds=60)
    assert [p.id for p in t.list_assignees()] == ["a"]
    fake.issues[0] = issue("RSA-1", assignee="b", assignee_name="Bob")  # the item changed hands
    now["t"] = 61.0
    assert [p.id for p in t.list_assignees()] == ["b"]


# ---- when an item became done


def test_a_done_item_knows_the_day_it_became_done_in_the_projects_timezone():
    histories = [move(stamp(3), "To Do", "Code Review"), move(stamp(8, "23:30", "-0400"), "Code Review", "Closed")]
    assert tracker(FakeJira([issue("RSA-1", "Closed", histories=histories)])).get_item("RSA-1").done_at == "2026-10-09"  # 23:30 New York on the 8th is the 9th in Colombo


def test_an_item_that_became_done_twice_is_done_since_the_last_time():
    histories = [move(stamp(3), "To Do", "Done"), move(stamp(5), "Done", "In Progress"), move(stamp(9), "In Progress", "Done")]
    assert tracker(FakeJira([issue("RSA-1", "Done", histories=histories)])).get_item("RSA-1").done_at == "2026-10-09"


def test_an_item_that_was_never_moved_but_is_done_was_done_when_it_was_created():
    assert tracker(FakeJira([issue("RSA-1", "Done", created=stamp(2))])).get_item("RSA-1").done_at == "2026-10-02"


def test_an_item_that_is_not_done_has_no_done_date_even_if_it_was_done_before():
    histories = [move(stamp(3), "To Do", "Done"), move(stamp(5), "Done", "In Progress")]
    assert tracker(FakeJira([issue("RSA-1", "In Progress", histories=histories)])).get_item("RSA-1").done_at is None


# ---- the scheduler's jobs share one reader


def test_a_job_arriving_while_the_sprint_field_is_being_looked_up_still_reads_the_sprints():
    fake = FakeJira([issue("RSA-1", sprints=[sprint(7)])])
    asked, second_has_read = threading.Event(), threading.Event()

    def slow_to_answer_the_first(request):
        if request.url.path == "/rest/api/3/field" and not asked.is_set():
            asked.set()
            second_has_read.wait(timeout=5)
        return fake(request)

    t = tracker(slow_to_answer_the_first)
    first = threading.Thread(target=t.list_items)
    first.start()
    assert asked.wait(timeout=5)
    seen = t.list_items()  # a second job, while Jira has not yet answered the first
    second_has_read.set()
    first.join(timeout=5)
    assert seen[0].sprint_id == "7"
    assert t.list_items()[0].sprint_id == "7"


def test_a_sprint_field_lookup_that_failed_is_asked_again_and_not_remembered_as_no_field():
    t = tracker(FakeJira([issue("RSA-1", sprints=[sprint(7)])], fail={"/rest/api/3/field": [401]}))
    with pytest.raises(JiraError):
        t.list_items()
    assert t.list_items()[0].sprint_id == "7"


# ---- comments, where the operator allows them (PM_JIRA_COMMENT_PROJECTS)


def posts(fake):
    return [r for r in fake.requests if r.method == "POST"]


def test_a_comment_is_added_in_an_allowed_project_and_reads_back_word_for_word():
    fake = FakeJira([issue("RSA-1")])
    t = tracker(fake, comment_projects=("RSA",))
    words = "From p1-agent-test (2026-10-09): working on RSA-1 today"

    made = t.add_comment("RSA-1", words, ["from-channel"])

    assert (made.item_id, made.body) == ("RSA-1", words)
    assert [c.body for c in t.list_comments("RSA-1")] == [words]  # so a second approval finds it and adds nothing
    assert [r.url.path for r in posts(fake)] == ["/rest/api/3/issue/RSA-1/comment"]
    assert t.writable is False  # comments are all it may write


def test_a_project_not_on_the_list_is_never_written_to():
    fake = FakeJira([issue("RSA-1")])
    t = tracker(fake, comment_projects=("BA",))

    assert t.refusal("comment", "RSA-1") == "comments are not allowed in Jira project RSA"
    with pytest.raises(TrackerReadOnlyError):
        t.add_comment("RSA-1", "hi")
    assert posts(fake) == []


def test_only_comments_are_written_even_where_allowed():
    fake = FakeJira([issue("RSA-1")])
    t = tracker(fake, comment_projects=("RSA",))

    assert "only comments" in t.refusal("create", None)
    with pytest.raises(TrackerReadOnlyError):
        t.create_item(TrackerItem(id="RSA-9", title="x", status="backlog", sprint_id="1", created_at="2026-10-01"))
    with pytest.raises(TrackerReadOnlyError):
        t.transition("RSA-1", "done")
    assert posts(fake) == []


def test_a_comment_jira_did_not_confirm_is_not_sent_twice():
    fake = FakeJira([issue("RSA-1")], fail={"/comment": [503, 503, 503]})
    t = tracker(fake, comment_projects=("RSA",))

    with pytest.raises(JiraError, match="did not add the comment to RSA-1 \\(HTTP 503\\)"):
        t.add_comment("RSA-1", "hi")
    assert len(posts(fake)) == 1


def test_the_allowed_projects_are_named_one_by_one():
    env = {"JIRA_BASE_URL": BASE, "JIRA_EMAIL": "me@example.invalid", "JIRA_API_TOKEN": "t", "PM_JIRA_PROJECTS": "*"}

    assert JiraTrackerSettings.from_env(env).comment_projects == ()
    assert JiraTrackerSettings.from_env({**env, "PM_JIRA_COMMENT_PROJECTS": " DEB, RSA "}).comment_projects == ("DEB", "RSA")
    with pytest.raises(JiraError, match="not \\*"):
        JiraTrackerSettings.from_env({**env, "PM_JIRA_COMMENT_PROJECTS": "*"})


def test_approving_writes_only_what_may_be_written_and_says_what_was_left():
    reference = {"channel_display_name": "p1-agent-test", "message_id": "m1", "date": "2026-10-09"}
    items = [
        {"kind": "comment", "item_id": "RSA-1", "body": "one", "reference": reference},
        {"kind": "create", "title": "new", "status": "blocked", "reference": {**reference, "message_id": "m2"}, "source_text": "x"},
    ]
    batch = SimpleNamespace(type="channel_tracker_changes", payload={"items": items})
    t = tracker(FakeJira([issue("RSA-1")]), comment_projects=("RSA",))

    plan = plan_writes(batch, tracker=t)

    assert [(op.kind, op.item_id) for op in plan.ops] == [("comment", "RSA-1")]
    assert [s["reason"] for s in plan.skipped] == ["only comments can be written to Jira: a new ticket is not created from here"]
