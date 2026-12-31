"""The Azure DevOps tracker (pm.adapters.azure_devops_tracker) against a simulated Azure DevOps. Nothing here reaches a real one."""

from __future__ import annotations

import base64
from dataclasses import replace
from pathlib import Path
from urllib.parse import unquote

import httpx
import pytest
from azure_devops_fake import (
    ENV,
    ORG,
    ORG_PATH,
    PROJECT,
    SPRINT_ONE,
    TOKEN,
    FakeAzureDevOps,
    settings,
    tracker,
    update,
    work,
)

from pm.adapters import tracker_factory
from pm.adapters.azure_devops_mapping import (
    AzureDevOpsError,
    AzureDevOpsStatusMap,
    AzureDevOpsTrackerSettings,
    SprintRules,
)
from pm.adapters.azure_devops_tracker import (
    AzureDevOpsTracker,
    comment_text,
    parse_ado_time,
    person_of,
)
from pm.adapters.tracker import (
    ItemFilter,
    ItemNotFoundError,
    Tracker,
    TrackerReadOnlyError,
)
from pm.item_keys import item_keys_of
from pm.state.snapshot import UNMAPPED

# ---- the credentials


def test_the_loader_token_is_never_used():
    """The loader's token can write work items; P2 must read with the read-only one alone."""
    loader = "loader-token-that-can-write"
    fake = FakeAzureDevOps([work(1)])
    built = AzureDevOpsTracker(AzureDevOpsTrackerSettings.from_env({**ENV, "AZURE_DEVOPS_LOADER_PAT": loader}), transport=httpx.MockTransport(fake))

    built.list_items()

    sent = [r.headers["authorization"] for r in fake.requests]
    assert sent and all(h == "Basic " + base64.b64encode(f":{TOKEN}".encode()).decode() for h in sent)
    assert not any(loader in str(r.headers) + str(r.url) + r.content.decode() for r in fake.requests)
    with pytest.raises(AzureDevOpsError, match="AZURE_DEVOPS_PAT"):
        AzureDevOpsTrackerSettings.from_env({k: v for k, v in ENV.items() if k != "AZURE_DEVOPS_PAT"} | {"AZURE_DEVOPS_LOADER_PAT": loader})


# ---- reading items


def test_items_are_read_as_p2s_items_with_the_prefix_status_sprint_and_people():
    fake = FakeAzureDevOps(
        [
            work(11, "Active", "Build the list", assignee=("ann@dt3.example", "Ann"), iteration=SPRINT_ONE),
            work(12, "Removed", "Dropped idea"),
        ]
    )

    items = {i.id: i for i in tracker(fake).list_items()}

    assert set(items) == {"FSP-11", "FSP-12"}
    first = items["FSP-11"]
    assert (first.title, first.status, first.status_label) == ("Build the list", "in_progress", "Active")
    assert (first.sprint_id, first.assignee_id) == (SPRINT_ONE, "ann@dt3.example")
    assert first.created_at == "2026-10-01"
    assert items["FSP-12"].status == "Removed"  # unlisted: passed on as Azure DevOps spells it (P2 then shows UNMAPPED)
    assert (items["FSP-12"].sprint_id, items["FSP-12"].assignee_id) == ("none", None)


def test_a_day_is_the_day_in_the_projects_timezone():
    fake = FakeAzureDevOps([work(1, created="2026-10-05T20:00:00.0000000Z")])  # 01:30 the next day in Colombo

    assert tracker(fake).get_item("FSP-1").created_at == "2026-10-06"


def test_blocked_since_and_done_at_come_from_the_item_itself_so_no_history_is_read():
    fake = FakeAzureDevOps(
        [
            work(1, "Blocked", **{"Microsoft.VSTS.Common.StateChangeDate": "2026-10-09T05:00:00Z"}),
            work(2, "Closed", **{"Microsoft.VSTS.Common.StateChangeDate": "2026-10-12T05:00:00Z", "Microsoft.VSTS.Common.ClosedDate": "2026-10-10T05:00:00Z"}),
            work(3, "Closed"),  # never moved: it was created closed
            work(4, "Active", **{"Microsoft.VSTS.Common.StateChangeDate": "2026-10-09T05:00:00Z"}),
        ]
    )

    items = {i.id: i for i in tracker(fake).list_items()}

    assert (items["FSP-1"].blocked_since, items["FSP-1"].done_at) == ("2026-10-09", None)
    assert (items["FSP-2"].blocked_since, items["FSP-2"].done_at) == (None, "2026-10-10")
    assert items["FSP-3"].done_at == "2026-10-01"
    assert (items["FSP-4"].blocked_since, items["FSP-4"].done_at) == (None, None)
    assert not [r for r in fake.requests if r.url.path.endswith("/updates")]


def test_only_the_work_item_types_in_the_mapping_are_asked_for():
    fake = FakeAzureDevOps([work(1)])

    tracker(fake).list_items()

    query = fake.bodies[0]["query"]
    assert "@project" in query and "IN ('User Story', 'Task', 'Bug')" in query


def test_no_named_field_is_asked_for_so_a_field_the_process_lacks_cannot_fail_the_read():
    fake = FakeAzureDevOps([work(1)])

    tracker(fake).list_items()

    batch = next(b for b in fake.bodies if "ids" in b)
    assert "fields" not in batch and "$expand" not in batch


def test_a_long_project_is_read_in_batches_of_200_and_an_item_the_token_cannot_see_is_left_out():
    fake = FakeAzureDevOps([work(n) for n in range(1, 451)], unseen={300})  # listed by the query, then answered null by the batch read

    items = tracker(fake).list_items()

    assert [len(b["ids"]) for b in fake.bodies if "ids" in b] == [200, 200, 50]
    assert len(items) == 449 and "FSP-300" not in {i.id for i in items}


def test_the_filter_works_the_same_as_for_the_other_trackers():
    fake = FakeAzureDevOps(
        [work(1, "Active", assignee=("a@x", "A"), iteration=SPRINT_ONE), work(2, "Active"), work(3, "Closed", assignee=("b@x", "B"), iteration=SPRINT_ONE)]
    )
    t = tracker(fake)

    assert [i.id for i in t.list_items(ItemFilter(sprint_id=SPRINT_ONE))] == ["FSP-1", "FSP-3"]
    assert [i.id for i in t.list_items(ItemFilter(status="in_progress", unassigned_only=True))] == ["FSP-2"]
    assert [i.id for i in t.list_items(ItemFilter(assignee_id="b@x"))] == ["FSP-3"]


def test_it_is_a_tracker():
    assert isinstance(tracker(FakeAzureDevOps([])), Tracker)


# ---- one item


def test_one_item_is_asked_for_alone_when_the_whole_read_is_not_fresh():
    fake = FakeAzureDevOps([work(5, "Active", "Only me"), work(6)])

    item = tracker(fake).get_item("FSP-5")

    assert item.title == "Only me"
    assert not [r for r in fake.requests if r.method == "POST"]  # no whole-project read


@pytest.mark.parametrize("item_id", ["FSP-999", "NOPE-5", "FSP-x", "5", "FSP-"])
def test_an_unknown_item_is_not_found(item_id):
    with pytest.raises(ItemNotFoundError):
        tracker(FakeAzureDevOps([work(5)])).get_item(item_id)


def test_an_item_of_a_project_p2_does_not_read_is_not_found():
    with pytest.raises(ItemNotFoundError):
        tracker(FakeAzureDevOps([work(5, project="Elsewhere")])).get_item("FSP-5")


def test_an_id_of_a_project_p2_is_not_set_to_read_is_not_found_and_asks_nothing():
    fake = FakeAzureDevOps([work(5, project="Elsewhere")])
    known = settings()
    extra = replace(known.mappings[PROJECT], project="Elsewhere", id_prefix="OTH")  # a mapping that is loaded but whose project is not in the list to read
    t = AzureDevOpsTracker(replace(known, mappings={**known.mappings, "Elsewhere": extra}), transport=httpx.MockTransport(fake), sleep=lambda s: None)

    for ask in (t.item_url, t.get_item):
        with pytest.raises(ItemNotFoundError):
            ask("OTH-5")
    assert fake.requests == [] and t.project_keys() == ("FSP",)


# ---- history


def test_the_history_is_the_state_moves_in_order_in_p2s_words_and_azure_devops_own():
    fake = FakeAzureDevOps(
        [work(7, "Blocked")],
        updates={
            7: [
                update(3, "2026-10-03T05:00:00Z", ("Active", "Blocked")),
                update(1, "2026-10-01T04:30:00Z", (None, "New")),  # the creation, not a move
                update(2, "2026-10-02T05:00:00.1234567Z", ("New", "Active")),
                update(4, None, None, **{"System.Title": {"oldValue": "a", "newValue": "b"}}),  # not a state change
                {"rev": 5, "revisedDate": "9999-01-01T00:00:00Z", "fields": {"System.State": {"oldValue": "Blocked", "newValue": "Active"}}},  # no moment can be told
            ]
        },
    )

    moves = tracker(fake).list_transitions("FSP-7")

    assert [(m.from_status, m.to_status, m.from_label, m.to_label) for m in moves] == [("backlog", "in_progress", "New", "Active"), ("in_progress", "blocked", "Active", "Blocked")]
    assert [m.changed_at[:10] for m in moves] == ["2026-10-02", "2026-10-03"]


def test_a_long_history_is_read_in_pages():
    moves = [update(r, f"2026-10-{(r % 28) + 1:02d}T05:00:00Z", ("New", "Active") if r % 2 else ("Active", "New")) for r in range(2, 252)]
    fake = FakeAzureDevOps([work(7)], updates={7: moves})

    assert len(tracker(fake).list_transitions("FSP-7")) == 250
    assert len([r for r in fake.requests if r.url.path.endswith("/updates")]) == 2


def test_an_item_with_no_history_has_no_moves_and_an_unknown_item_is_an_error():
    t = tracker(FakeAzureDevOps([work(7)]))

    assert t.list_transitions("FSP-7") == []
    with pytest.raises(ItemNotFoundError):
        t.list_transitions("FSP-8")


# ---- comments


def test_comments_are_plain_text_oldest_first_and_read_across_pages():
    fake = FakeAzureDevOps(
        [work(7)],
        comments={
            7: [
                [{"id": 2, "text": "<div>Second &amp; last</div>", "createdBy": {"uniqueName": "bo@x", "displayName": "Bo"}, "createdDate": "2026-10-03T05:00:00Z"}],
                [{"id": 1, "text": "<p>First</p>", "createdBy": {"uniqueName": "ann@x", "displayName": "Ann"}, "createdDate": "2026-10-02T05:00:00Z"}],
            ]
        },
    )

    comments = tracker(fake).list_comments("FSP-7")

    assert [(c.id, c.body, c.author_id) for c in comments] == [(1, "First", "ann@x"), (2, "Second & last", "bo@x")]


def test_the_comments_of_an_unknown_item_are_an_error():
    with pytest.raises(ItemNotFoundError):
        tracker(FakeAzureDevOps([])).list_comments("FSP-1")


# ---- sprints and people


def test_sprints_are_listed_by_the_path_items_name_them_with_and_an_undated_one_is_left_out():
    t = tracker(FakeAzureDevOps([work(1, iteration=SPRINT_ONE)]))

    sprints = t.list_sprints()

    assert [(s.id, s.display_name, s.start_date, s.end_date) for s in sprints] == [
        (SPRINT_ONE, "Sprint 1", "2026-10-05", "2026-10-16"),
        (f"{PROJECT}\\Sprint 2", "Sprint 2", "2026-10-19", "2026-10-30"),
    ]
    assert t.list_items()[0].sprint_id == sprints[0].id  # the same word on the item and in the list


def test_a_project_with_no_iteration_tree_has_no_sprints():
    assert tracker(FakeAzureDevOps([], sprints=None)).list_sprints() == []


def test_the_roster_is_the_item_owners_and_the_team_members_the_token_may_read():
    fake = FakeAzureDevOps(
        [work(1, assignee=("ann@x", "Ann Owner")), work(2, assignee=("gone@x", "Former Colleague"))],
        teams={"t1": [{"uniqueName": "ann@x", "displayName": "Ann Team"}, {"uniqueName": "cy@x", "displayName": "Cy Silent"}]},
    )
    t = tracker(fake)

    assert {a.id: a.display_name for a in t.list_assignees()} == {"ann@x": "Ann Team", "gone@x": "Former Colleague", "cy@x": "Cy Silent"}
    assert t.roster_note is None


def test_without_permission_to_read_teams_the_roster_is_the_owners_and_says_so():
    t = tracker(FakeAzureDevOps([work(1, assignee=("ann@x", "Ann"))], teams=None))

    assert [(a.id, a.display_name) for a in t.list_assignees()] == [("ann@x", "Ann")]
    assert "may not read teams" in t.roster_note


# ---- ids and links


def test_item_ids_are_found_in_text_and_linked_back_to_their_pages():
    t = tracker(FakeAzureDevOps([work(1234)]))

    assert t.project_keys() == ("FSP",)
    assert item_keys_of(t).find("fixed FSP-1234 and UTF-8, see FSP-7") == ["FSP-1234", "FSP-7"]
    assert t.item_url("FSP-1234") == f"{ORG}{ORG_PATH}/Field%20Service%20Portal/_workitems/edit/1234"


# ---- the statuses and the 15 attributes in use


def test_the_states_in_use_are_counted_by_azure_devops_own_name_for_each_project():
    t = tracker(FakeAzureDevOps([work(1, "Active"), work(2, "Active"), work(3, "Removed")]))

    assert t.status_names_in_use() == {PROJECT: {"Active": 2, "Removed": 1}}


def test_the_attributes_are_counted_by_how_many_items_carry_their_field():
    t = tracker(FakeAzureDevOps([work(1, **{"System.Tags": "Epic A", "Microsoft.VSTS.Scheduling.OriginalEstimate": 5}), work(2, **{"System.Tags": "Epic A"}), work(3)]))

    found = t.attribute_coverage()[PROJECT]

    assert (found["epic_name"], found["estimated_effort"], found["actual_effort"]) == (2, 1, 0)
    assert found["task_description"] == 3
    assert found["task_id"] == 3  # the id is beside the fields in a real work item, not among them
    assert [a for a, n in found.items() if n is None] == ["feature_name", "effort_at_completion", "variance", "capacity", "variance_reason"]


# ---- two projects, each read by its own mapping

OTHER = "Customer Portal"


def two_projects(**kw):
    """Field Service Portal as before, and a second project on a different process: its own prefix, work types, states and sprint rules."""
    first = settings(**kw)
    second = replace(
        first.mappings[PROJECT],
        project=OTHER,
        id_prefix="CP",
        work_types=("Product Backlog Item",),
        statuses=AzureDevOpsStatusMap({"in_progress": ["Committed"], "done": ["Done"]}),
        sprints=SprintRules(no_sprint=(OTHER, f"{OTHER}\\Icebox"), depth=3),
    )
    return replace(first, projects=(PROJECT, OTHER), mappings={**first.mappings, OTHER: second})


def two_project_fake(**kw):
    return FakeAzureDevOps(
        [
            work(1, "Active"),
            work(7, "Committed", project=OTHER, kind="Product Backlog Item", iteration=f"{OTHER}\\Icebox"),
            work(8, "Active", project=OTHER, kind="Product Backlog Item", iteration=f"{OTHER}\\Sprint 4"),
        ],
        **kw,
    )


def test_each_project_is_read_with_its_own_prefix_table_and_work_types():
    fake = two_project_fake()
    t = AzureDevOpsTracker(two_projects(), transport=httpx.MockTransport(fake), sleep=lambda s: None)

    items = {i.id: (i.status, i.status_label, i.sprint_id) for i in t.list_items()}

    assert items == {
        "FSP-1": ("in_progress", "Active", "none"),
        "CP-7": ("in_progress", "Committed", "none"),  # in the second project's own "no sprint" path
        "CP-8": ("Active", "Active", f"{OTHER}\\Sprint 4"),  # "Active" is not in the second project's table: passed on, never guessed
    }
    queries = [b["query"] for b in fake.bodies if "query" in b]
    assert "IN ('User Story', 'Task', 'Bug')" in queries[0] and "IN ('Product Backlog Item')" in queries[1]
    assert t.project_keys() == ("CP", "FSP")
    assert t.item_url("CP-7").endswith("/Customer%20Portal/_workitems/edit/7")
    assert t.status_names_in_use() == {PROJECT: {"Active": 1}, OTHER: {"Active": 1, "Committed": 1}}


def test_each_project_reads_as_deep_an_iteration_tree_as_its_own_file_says():
    fake = two_project_fake()
    t = AzureDevOpsTracker(two_projects(), transport=httpx.MockTransport(fake), sleep=lambda s: None)

    t.list_sprints()

    depths = {unquote(r.url.path).split("/")[2]: r.url.params["$depth"] for r in fake.requests if r.url.path.endswith("/classificationnodes/iterations")}
    assert depths == {PROJECT: "10", OTHER: "3"}


def test_the_history_of_an_item_is_read_with_its_own_projects_table():
    fake = two_project_fake(updates={7: [update(2, "2026-10-02T05:00:00Z", ("Approved", "Committed"))]})
    t = AzureDevOpsTracker(two_projects(), transport=httpx.MockTransport(fake), sleep=lambda s: None)

    (move,) = t.list_transitions("CP-7")

    assert (move.from_status, move.to_status) == ("Approved", "in_progress")  # Approved is not in the second project's table; Committed is


# ---- it only reads


def test_reading_writes_nothing_to_azure_devops():
    fake = FakeAzureDevOps([work(1), work(2, "Blocked")], updates={1: [update(2, "2026-10-02T05:00:00Z", ("New", "Active"))]}, teams={"t": []})
    t = tracker(fake)

    t.list_items(), t.get_item("FSP-1"), t.list_transitions("FSP-1"), t.list_comments("FSP-1"), t.list_sprints(), t.list_assignees()

    assert fake.writes == []
    assert {r.method for r in fake.requests} == {"GET", "POST"}
    assert {urlpath(r) for r in fake.requests if r.method == "POST"} == {"/Field Service Portal/_apis/wit/wiql", "/_apis/wit/workitemsbatch"}


def urlpath(request):
    return unquote(request.url.path)[len(ORG_PATH) :]


def test_a_write_is_refused_in_so_many_words_and_sends_nothing():
    fake = FakeAzureDevOps([work(1)])
    t = tracker(fake)
    item = t.get_item("FSP-1")
    before = len(fake.requests)

    with pytest.raises(TrackerReadOnlyError, match="not added to Azure DevOps"):
        t.add_comment("FSP-1", "hello")
    with pytest.raises(TrackerReadOnlyError, match="not created in Azure DevOps"):
        t.create_item(item)
    with pytest.raises(TrackerReadOnlyError, match="not moved in Azure DevOps"):
        t.transition("FSP-1", "done")
    assert len(fake.requests) == before


# ---- when Azure DevOps will not answer


@pytest.mark.parametrize(
    ("status", "message"),
    [(401, "rejected the credentials \\(HTTP 401\\)"), (203, "rejected the credentials \\(HTTP 203\\)"), (403, "refused access \\(HTTP 403\\)"), (500, "HTTP 500")],
)
def test_a_refusal_is_explained_and_never_carries_the_token(status, message):
    fake = FakeAzureDevOps([work(1)], fail={"wiql": [status]})

    with pytest.raises(AzureDevOpsError, match=message) as caught:
        tracker(fake).list_items()

    assert TOKEN not in str(caught.value)


def test_a_busy_azure_devops_is_asked_again_and_waited_for():
    slept: list[float] = []
    fake = FakeAzureDevOps([work(1)], fail={"wiql": [429, 503]})

    assert [i.id for i in tracker(fake, slept=slept).list_items()] == ["FSP-1"]
    assert len(slept) == 2


def test_an_azure_devops_that_stays_busy_gives_up_with_its_status():
    with pytest.raises(AzureDevOpsError, match="HTTP 503"):
        tracker(FakeAzureDevOps([work(1)], fail={"wiql": [503, 503, 503]})).list_items()


def test_an_unreachable_azure_devops_is_reported_without_the_address_or_token():
    def down(request):
        raise httpx.ConnectError("no route", request=request)

    with pytest.raises(AzureDevOpsError, match="could not reach Azure DevOps") as caught:
        AzureDevOpsTracker(settings(), transport=httpx.MockTransport(down), sleep=lambda s: None).list_items()

    assert TOKEN not in str(caught.value) and "invalid" not in str(caught.value)


def test_an_answer_that_is_not_json_is_reported():
    def page(request):
        return httpx.Response(200, text="<html>sign in</html>")

    with pytest.raises(AzureDevOpsError, match="expected JSON"):
        AzureDevOpsTracker(settings(), transport=httpx.MockTransport(page), sleep=lambda s: None).list_items()


def test_a_second_read_inside_the_cache_time_asks_azure_devops_nothing():
    fake = FakeAzureDevOps([work(1)])
    now = [0.0]
    t = tracker(fake, clock=lambda: now[0])

    t.list_items()
    asked = len(fake.requests)
    now[0] = 30.0
    t.list_items()
    assert len(fake.requests) == asked
    now[0] = 61.0
    t.list_items()
    assert len(fake.requests) > asked


# ---- when Azure DevOps answers in a shape this reader does not expect


def answering(body):
    """A tracker whose Azure DevOps answers every request with this JSON, whatever was asked."""
    return AzureDevOpsTracker(settings(), transport=httpx.MockTransport(lambda request: httpx.Response(200, json=body)), sleep=lambda s: None)


EVERY_READ = [
    lambda t: t.list_items(),
    lambda t: t.get_item("FSP-1"),
    lambda t: t.list_comments("FSP-1"),
    lambda t: t.list_transitions("FSP-1"),
    lambda t: t.list_sprints(),
    lambda t: t.list_assignees(),
    lambda t: t.status_names_in_use(),
    lambda t: t.attribute_coverage(),
]


@pytest.mark.parametrize("read", EVERY_READ)
def test_a_reply_of_the_wrong_shape_is_an_azure_devops_error_that_says_so_on_every_read(read):
    with pytest.raises(AzureDevOpsError, match="not in the expected shape") as caught:
        read(answering({"unexpected": True}))

    assert TOKEN not in str(caught.value) and ORG not in str(caught.value)


def test_the_error_names_what_was_missing_from_the_reply():
    with pytest.raises(AzureDevOpsError, match="KeyError: 'workItems'"):
        answering({"unexpected": True}).list_items()


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ({"id": 1}, "KeyError: 'fields'"),  # a work item with no fields at all
        ({"id": 1, "fields": {"System.TeamProject": PROJECT}}, "KeyError: 'System.CreatedDate'"),
        ({"id": 1, "fields": {**work(1)["fields"], "System.CreatedDate": "not a date"}}, "ValueError"),
        ({"id": "one", "fields": work(1)["fields"]}, "ValueError"),
    ],
)
def test_a_work_item_that_is_not_what_it_should_be_is_reported_not_guessed_at(body, message):
    with pytest.raises(AzureDevOpsError, match=message):
        answering(body).get_item("FSP-1")


def test_an_item_that_is_not_found_and_a_refused_read_are_still_what_they_were():
    """The guard only turns a wrong shape into a clear error: a missing item and a refused token keep their own errors."""
    with pytest.raises(ItemNotFoundError):
        tracker(FakeAzureDevOps([])).get_item("FSP-1")
    with pytest.raises(AzureDevOpsError, match="rejected the credentials"):
        tracker(FakeAzureDevOps([work(1)], fail={"wiql": [401]})).list_items()


# ---- small readers


def test_timestamps_with_seven_fractional_digits_are_read():
    assert parse_ado_time("2026-10-22T08:15:00.1234567Z") == parse_ado_time("2026-10-22T13:45:00.123456+05:30")


def test_an_identity_is_read_from_an_object_or_a_name_and_address():
    assert person_of({"displayName": "Ann", "uniqueName": "ann@x"}) == ("ann@x", "Ann")
    assert person_of("Ann Lee <ann@x>") == ("ann@x", "Ann Lee")
    assert person_of(None) is None and person_of("  ") is None


def test_a_comment_is_reduced_to_its_text():
    assert comment_text("<div>a &lt;b&gt;<br/>c</div>") == "a <b>\nc"


# ---- the factory and the snapshot


def test_pm_tracker_azure_devops_gives_one_shared_azure_devops_tracker(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PM_TRACKER", "azure_devops")
    tracker_factory.reset_tracker_cache()
    try:
        first, second = tracker_factory.get_tracker(), tracker_factory.get_tracker()
        assert isinstance(first, AzureDevOpsTracker) and first is second
    finally:
        tracker_factory.reset_tracker_cache()


def test_pm_tracker_azure_devops_without_its_settings_fails_loudly(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("PM_TRACKER", "azure_devops")
    tracker_factory.reset_tracker_cache()
    with pytest.raises(AzureDevOpsError, match="AZURE_DEVOPS_ORG_URL"):
        tracker_factory.get_tracker()


def test_the_default_tracker_is_still_the_mock(monkeypatch):
    monkeypatch.delenv("PM_TRACKER", raising=False)

    assert tracker_factory.tracker_kind() == "mock"


def test_the_snapshot_holds_azure_devops_items_with_an_unlisted_state_as_unmapped(monkeypatch, seeded_db_path):
    from pm.state.snapshot import build_current_snapshot

    fake = FakeAzureDevOps([work(1, "Active", assignee=("ann@x", "Ann"), iteration=SPRINT_ONE), work(2, "Removed")])
    monkeypatch.setenv("PM_TRACKER", "azure_devops")
    monkeypatch.setitem(tracker_factory._built, "azure_devops", tracker(fake))

    snapshot = build_current_snapshot(db_path=seeded_db_path)

    assert {i.id: (i.status, i.raw_status) for i in snapshot.items} == {"FSP-1": ("in_progress", "in_progress"), "FSP-2": (UNMAPPED, "Removed")}


# ---- the check script


def _script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("check_azure_devops_tracker", Path(__file__).resolve().parents[2] / "scripts" / "check_azure_devops_tracker.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_script_answers_help_without_reading_anything(capsys):
    with pytest.raises(SystemExit) as stop:
        _script().main(["--help"])
    assert stop.value.code == 0 and "Read-only check" in capsys.readouterr().out


def test_the_script_names_what_is_missing_and_prints_no_secret(capsys, monkeypatch, tmp_path):
    for name in ENV:
        monkeypatch.delenv(name, raising=False)

    assert _script().main(["--env-file", str(tmp_path / "none.env")]) == 1

    out = capsys.readouterr().out
    assert "FAILED, nothing read" in out and "AZURE_DEVOPS_PAT" in out


def test_the_script_reports_items_states_attributes_and_what_the_morning_rebuild_costs(capsys, monkeypatch, tmp_path):
    env = tmp_path / "azure.env"
    env.write_text("".join(f"{k}={v}\n" for k, v in ENV.items()))
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    script = _script()
    fake = FakeAzureDevOps(
        [work(1, "Active", assignee=("ann@x", "Ann"), iteration=SPRINT_ONE, **{"System.Tags": "Epic A"}), work(2, "Removed")],
        updates={1: [update(2, "2026-10-02T05:00:00Z", ("New", "Active"))]},
        teams={"t": []},
    )
    monkeypatch.setattr(script, "AzureDevOpsTracker", lambda s: AzureDevOpsTracker(s, transport=httpx.MockTransport(fake), sleep=lambda x: None))

    assert script.main(["--env-file", str(env)]) == 0

    out = capsys.readouterr().out
    assert "2 items read in" in out and "1 people on the roster" in out and "FSP-<number>" in out
    assert "'Active'" in out and "-> in_progress" in out
    assert "'Removed'" in out and "UNMAPPED" in out and "1 of 2 items are in a state the table does not map" in out
    assert "epic_name" in out and "System.Tags" in out and "1 of 2" in out
    assert "microsoft.vsts.scheduling.completedwork" in out.lower() and "no item carries it" in out  # a field no item has is called out
    assert "feature_name" in out and "item-model" in out  # an attribute not read from a field says what it is instead
    assert "2 requests (one per item)" in out
    assert "backlog -> in_progress" in out
    assert "The 15 attributes of FSP-1, resolved" in out and "cannot compute: needs actual effort" in out  # no time is logged on the sample item
    assert TOKEN not in out and "Retry" not in out


# ---- comments, where the operator allows them (PM_AZURE_DEVOPS_COMMENT_PROJECTS)


def posted(fake):
    return [r for r in fake.writes if r.method == "POST"]


def test_a_comment_is_added_in_an_allowed_project_and_reads_back_word_for_word():
    fake = FakeAzureDevOps([work(1)])
    t = tracker(fake, comment_projects=(PROJECT,))
    words = 'From p1-agent-test (2026-10-09): "FSP-1" is <half> done & waiting\nsecond line'

    made = t.add_comment("FSP-1", words, ["from-channel"])

    assert (made.item_id, made.body, made.tags) == ("FSP-1", words, ["from-channel"])
    assert [c.body for c in t.list_comments("FSP-1")] == [words]  # what stops it being added twice
    (sent,) = posted(fake)
    assert urlpath(sent) == f"/{PROJECT}/_apis/wit/workItems/1/comments" and sent.url.params["api-version"] == "7.1-preview.4"


@pytest.mark.parametrize("status", [401, 403, 500])
def test_a_refused_comment_is_sent_once_and_says_why_without_the_token(status):
    fake = FakeAzureDevOps([work(1)])
    t = tracker(fake, comment_projects=(PROJECT,))
    t.get_item("FSP-1")
    fake.fail = {"/comments": [status, status]}

    with pytest.raises(AzureDevOpsError) as refused:
        t.add_comment("FSP-1", "hello")

    assert len([r for r in fake.requests if urlpath(r).endswith("/comments")]) == 1
    assert ("Work Items (read and write)" in str(refused.value)) is (status != 500)
    assert TOKEN not in str(refused.value)


@pytest.mark.parametrize(("allowed", "kind", "item", "written"), [
    ((PROJECT,), "comment", "FSP-1", True),
    ((PROJECT,), "create", None, False),
    ((PROJECT,), "comment", "DEB-1", False),
    (("Another project",), "comment", "FSP-1", False),
    ((), "comment", "FSP-1", False),
])
def test_only_a_comment_on_an_allowed_projects_item_can_be_written(allowed, kind, item, written):
    assert tracker(FakeAzureDevOps([work(1)]), comment_projects=allowed).can_write(kind, item) is written


def test_nothing_is_sent_for_a_comment_on_a_project_that_is_not_allowed():
    fake = FakeAzureDevOps([work(1)])

    with pytest.raises(TrackerReadOnlyError, match="not added to Azure DevOps"):
        tracker(fake, comment_projects=("Another project",)).add_comment("FSP-1", "hello")

    assert fake.requests == []


def test_the_projects_that_may_be_commented_on_are_named_one_by_one():
    env = {**ENV, "PM_AZURE_DEVOPS_COMMENT_PROJECTS": f" {PROJECT} "}
    assert AzureDevOpsTrackerSettings.from_env(env).comment_projects == (PROJECT,)
    assert AzureDevOpsTrackerSettings.from_env(ENV).comment_projects == ()
    with pytest.raises(AzureDevOpsError, match="not \\*"):
        AzureDevOpsTrackerSettings.from_env({**env, "PM_AZURE_DEVOPS_COMMENT_PROJECTS": "*"})


def test_an_approved_card_adds_its_comment_once():
    from types import SimpleNamespace

    from pm.approval import tracker_apply

    fake = FakeAzureDevOps([work(1)])
    t = tracker(fake, comment_projects=(PROJECT,))
    item = {"kind": "comment", "item_id": "FSP-1", "body": "From p1-agent-test (2026-10-09): working on FSP-1", "tags": [],
            "reference": {"channel_display_name": "p1-agent-test", "message_id": "m1", "date": "2026-10-09"}}
    proposal = SimpleNamespace(type=next(iter(tracker_apply.TRACKER_WRITE_TYPES)), payload={"items": [item]})

    tracker_apply.write(tracker_apply.plan_writes(proposal, tracker=t), t)

    assert [c.body for c in t.list_comments("FSP-1")] == [item["body"]] and len(posted(fake)) == 1
    with pytest.raises(tracker_apply.TrackerApplyRefused, match="already has this comment"):
        tracker_apply.plan_writes(proposal, tracker=t)
