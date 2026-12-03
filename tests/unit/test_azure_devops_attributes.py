"""The PRD's 15 attributes (Appendix B) resolved from one Azure DevOps work item: what each comes from, and what is never made up."""

from __future__ import annotations

from dataclasses import replace

import httpx
import pytest
from azure_devops_fake import (
    PROJECT,
    SPRINT_ONE,
    TOKEN,
    FakeAzureDevOps,
    settings,
    tracker,
    work,
)

from pm.adapters.azure_devops_attributes import (
    CONFIGURATION,
    Quantity,
    Resolved,
    resolve_attributes,
)
from pm.adapters.azure_devops_mapping import (
    ATTRIBUTES,
    Attribute,
    AzureDevOpsError,
    AzureDevOpsMapping,
)
from pm.adapters.azure_devops_tracker import AzureDevOpsTracker
from pm.adapters.tracker import ItemNotFoundError

ESTIMATE, ACTUAL, REMAINING = "Microsoft.VSTS.Scheduling.OriginalEstimate", "Microsoft.VSTS.Scheduling.CompletedWork", "Microsoft.VSTS.Scheduling.RemainingWork"


def mapping() -> AzureDevOpsMapping:
    return settings().mappings[PROJECT]


def sample(**fields):
    """A work item with a value in every field the mapping reads: 10 hours estimated, 6 logged, 5 to go."""
    every = {"System.Tags": "Pricing", "System.Parent": 7, ESTIMATE: 10, ACTUAL: 6, REMAINING: 5, **fields}
    return work(42, "Active", "Build the list", assignee=("ann@dt3.example", "Ann"), iteration=SPRINT_ONE, **every)


def resolved(raw=None, **kw):
    return resolve_attributes(mapping(), raw or sample(), **kw)


def test_every_one_of_the_15_attributes_is_resolved_from_a_sample_work_item_in_the_prds_order():
    found = resolved(capacity=Quantity(80, "hours"))

    assert tuple(found) == ATTRIBUTES
    assert {name: (r.value, r.source, r.unit) for name, r in found.items()} == {
        "epic_name": ("Pricing", "System.Tags", None),
        "task_id": (42, "System.Id", None),
        "task_description": ("Build the list", "System.Title", None),
        "assigned_to": ("ann@dt3.example", "System.AssignedTo", None),
        "status": ("in_progress", "System.State", None),
        "parent": (7, "System.Parent", None),
        "sprint_no": (SPRINT_ONE, "System.IterationPath", None),
        "estimated_effort": (10.0, ESTIMATE, "hours"),
        "actual_effort": (6.0, ACTUAL, "hours"),
        "effort_to_complete": (5.0, REMAINING, "hours"),
        "feature_name": (None, "item model (LR-12)", None),
        "effort_at_completion": (11.0, "calculated", "hours"),  # actual + effort to complete
        "variance": (1.0, "calculated", "hours"),  # effort at completion - estimate: over the estimate is positive
        "capacity": (80, CONFIGURATION, "hours"),
        "variance_reason": (None, "no source (LR-48)", None),
    }


def test_an_attribute_with_no_value_says_why_and_the_ones_with_a_value_say_nothing():
    found = resolved()

    assert [name for name, r in found.items() if r.value is None] == ["feature_name", "capacity", "variance_reason"]
    assert all(r.reason for name, r in found.items() if r.value is None)
    assert all(r.reason is None for r in found.values() if r.value is not None)


# ---- the calculated ones are made from the others, and are never made from zeros


def test_a_task_with_no_logged_time_has_no_effort_at_completion_rather_than_one_made_from_zero():
    raw = sample()
    del raw["fields"][ACTUAL]

    found = resolved(raw)

    assert found["actual_effort"].value is None
    assert found["effort_at_completion"] == Resolved(None, "calculated", "cannot compute: needs actual effort")
    assert found["variance"] == Resolved(None, "calculated", "cannot compute: needs effort at completion")  # not 0 - 10


def test_a_task_with_nothing_left_to_do_is_a_figure_and_a_task_with_no_remaining_field_is_not():
    done = sample(**{REMAINING: 0})
    unknown = sample()
    del unknown["fields"][REMAINING]

    assert resolved(done)["effort_at_completion"].value == 6.0  # a zero that was written is a value
    assert resolved(unknown)["effort_at_completion"].reason == "cannot compute: needs effort to complete"


def test_variance_needs_the_estimate_and_says_so():
    raw = sample()
    del raw["fields"][ESTIMATE]

    found = resolved(raw)

    assert found["effort_at_completion"].value == 11.0
    assert found["variance"] == Resolved(None, "calculated", "cannot compute: needs estimated effort")


@pytest.mark.parametrize(("estimate", "variance"), [(10, 1.0), (11, 0.0), (14, -3.0)])
def test_variance_is_effort_at_completion_minus_the_estimate_so_over_the_estimate_is_positive(estimate, variance):
    assert resolved(sample(**{ESTIMATE: estimate}))["variance"].value == variance


def test_two_figures_missing_are_both_named():
    raw = sample()
    del raw["fields"][ACTUAL], raw["fields"][REMAINING]

    assert resolved(raw)["effort_at_completion"].reason == "cannot compute: needs actual effort, effort to complete"


# ---- capacity comes from configuration, never from the work item


def test_capacity_is_never_read_from_the_work_item_and_is_labelled_as_configuration():
    without = resolved()["capacity"]
    given = resolved(capacity=Quantity(64, "hours"))["capacity"]

    assert without == Resolved(None, CONFIGURATION, "no capacity is configured for this person and sprint")
    assert given == Resolved(64, CONFIGURATION, unit="hours")


def test_a_capacity_of_zero_is_a_capacity_and_not_an_absence():
    assert resolved(capacity=Quantity(0, "hours"))["capacity"] == Resolved(0, CONFIGURATION, unit="hours")


# ---- what a work item can lack


def test_a_work_item_with_few_fields_resolves_every_attribute_and_none_is_invented():
    found = resolve_attributes(mapping(), work(9, "New", "Bare"))  # no tags, parent, owner, sprint or effort

    assert tuple(found) == ATTRIBUTES
    assert found["task_id"].value == 9 and found["task_description"].value == "Bare" and found["status"].value == "backlog"
    assert found["sprint_no"].value == "none"  # the iteration path is the project's root: in no sprint
    for name in ("epic_name", "parent", "assigned_to", "estimated_effort", "actual_effort", "effort_to_complete", "effort_at_completion", "variance"):
        assert found[name].value is None and found[name].reason, name


def test_a_state_the_mapping_does_not_list_is_passed_on_as_azure_devops_spells_it_and_flagged():
    found = resolve_attributes(mapping(), work(9, "Removed", "Dropped"))

    assert found["status"] == Resolved("Removed", "System.State", "UNMAPPED: the mapping file does not list this state")


def test_the_person_is_the_sign_in_address_whatever_shape_azure_devops_gives():
    as_text = sample()
    as_text["fields"]["System.AssignedTo"] = "Ann Lee <ann@dt3.example>"

    assert resolved()["assigned_to"].value == resolved(as_text)["assigned_to"].value == "ann@dt3.example"


def test_an_attribute_marked_calculated_that_the_prd_does_not_calculate_is_refused():
    wrong = replace(mapping(), attributes={**mapping().attributes, "parent": Attribute(kind="calculated")})

    with pytest.raises(AzureDevOpsError, match="marks parent as calculated"):
        resolve_attributes(wrong, sample())


def test_the_mapping_decides_which_field_each_attribute_comes_from():
    elsewhere = replace(mapping(), attributes={**mapping().attributes, "estimated_effort": Attribute(kind="field", reference_name="Custom.Points")})

    found = resolve_attributes(elsewhere, sample(**{"Custom.Points": 3}))

    assert (found["estimated_effort"].value, found["estimated_effort"].source) == (3.0, "Custom.Points")


# ---- through the tracker


def test_the_tracker_resolves_the_attributes_of_one_item_it_asks_azure_devops_for_alone():
    fake = FakeAzureDevOps([sample()])

    found = tracker(fake).attributes_of("FSP-42", capacity=Quantity(80, "hours"))

    assert found["effort_at_completion"].value == 11.0 and found["capacity"].value == 80
    assert [r.method for r in fake.requests] == ["GET"] and fake.writes == []


@pytest.mark.parametrize("item_id", ["FSP-999", "NOPE-1", "FSP-x"])
def test_the_attributes_of_an_unknown_item_are_not_found(item_id):
    with pytest.raises(ItemNotFoundError):
        tracker(FakeAzureDevOps([sample()])).attributes_of(item_id)


def test_the_attributes_of_an_item_of_another_project_are_not_found():
    with pytest.raises(ItemNotFoundError):
        tracker(FakeAzureDevOps([work(5, project="Elsewhere")])).attributes_of("FSP-5")


def test_a_reply_of_the_wrong_shape_is_an_error_that_says_so_and_carries_no_token():
    broken = AzureDevOpsTracker(settings(), transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"unexpected": True})), sleep=lambda s: None)

    with pytest.raises(AzureDevOpsError, match="not in the expected shape") as caught:
        broken.attributes_of("FSP-1")

    assert TOKEN not in str(caught.value)


# ---- units (G-46): every effort figure is labelled, and effort in two units is never added or compared

POINTS = "Microsoft.VSTS.Scheduling.StoryPoints"


def in_points():
    """A project that estimates in story points: the estimate is points, the time fields are hours."""
    attributes = {**mapping().attributes, "estimated_effort": Attribute(kind="field", reference_name=POINTS, unit="points")}
    return replace(mapping(), attributes=attributes)


def test_a_project_that_estimates_in_points_labels_the_estimate_in_points():
    found = resolve_attributes(in_points(), sample(**{POINTS: 5}))

    assert (found["estimated_effort"].value, found["estimated_effort"].unit) == (5.0, "points")
    assert (found["actual_effort"].unit, found["effort_to_complete"].unit) == ("hours", "hours")


def test_hours_and_points_are_never_compared_so_variance_says_the_units_differ():
    found = resolve_attributes(in_points(), sample(**{POINTS: 5}))

    assert found["effort_at_completion"] == Resolved(11.0, "calculated", unit="hours")  # logged hours and hours to go are both hours
    assert found["variance"] == Resolved(None, "calculated", "cannot compute: effort at completion is in hours but estimated effort is in points")


def test_actual_and_remaining_in_different_units_do_not_add_up():
    attributes = {**mapping().attributes, "actual_effort": Attribute(kind="field", reference_name=ACTUAL, unit="points")}

    found = resolve_attributes(replace(mapping(), attributes=attributes), sample())

    assert found["effort_at_completion"] == Resolved(None, "calculated", "cannot compute: actual effort is in points but effort to complete is in hours")


def test_a_missing_effort_figure_still_says_which_unit_it_would_have_been_in():
    raw = sample()
    del raw["fields"][ACTUAL]

    found = resolved(raw)

    assert (found["actual_effort"].value, found["actual_effort"].unit) == (None, "hours")


def test_capacity_needs_its_unit_so_a_bare_number_is_refused_and_not_taken_for_hours():
    with pytest.raises(AzureDevOpsError, match="never a bare number"):
        resolved(capacity=80)


def test_a_quantity_is_in_hours_or_points_and_nothing_else():
    with pytest.raises(AzureDevOpsError, match="hours or points, not 'days'"):
        Quantity(3, "days")
