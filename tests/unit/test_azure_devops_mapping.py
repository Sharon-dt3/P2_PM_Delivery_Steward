"""The mapping files of the Azure DevOps tracker (config/azure_devops/<project>.yaml) and the settings that find them: what is accepted, and what is refused and how."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from azure_devops_fake import ENV, PROJECT, TOKEN

from pm.adapters.azure_devops_mapping import (
    ATTRIBUTES,
    DEFAULT_MAPPING_DIR,
    AzureDevOpsError,
    AzureDevOpsMapping,
    AzureDevOpsTrackerSettings,
    file_name_of,
)

OTHER = "Customer Portal 2"


def table(**changes):
    """The real file's content, as a table that a test can break one part of."""
    data = yaml.safe_load((DEFAULT_MAPPING_DIR / file_name_of(PROJECT)).read_text(encoding="utf-8"))
    data.update(changes)
    return data


def folder(tmp_path, *files: dict):
    """A folder of mapping files, one per table given, each named after its project."""
    for data in files:
        (tmp_path / file_name_of(data["project"])).write_text(yaml.safe_dump(data), encoding="utf-8")
    return tmp_path


def another(**changes):
    """A second project on a different process: its own prefix, work types and states."""
    own = {
        "project": OTHER,
        "id_prefix": "CP",
        "work_types": ["Product Backlog Item", "Bug"],
        "statuses": {"backlog": ["New", "Approved"], "in_progress": ["Committed"], "done": ["Done"]},
        "sprints": {"no_sprint": [OTHER, f"{OTHER}\\Icebox"], "depth": 3},
    }
    return table(**{**own, **changes})


# ---- the file in the repository


def test_the_mapping_file_in_the_repository_loads_and_names_all_15_attributes():
    found = AzureDevOpsMapping.for_project(PROJECT)

    assert (found.project, found.id_prefix) == (PROJECT, "FSP")
    assert tuple(found.attributes) == ATTRIBUTES
    kinds = [a.kind for a in found.attributes.values()]
    assert (kinds.count("field"), kinds.count("item-model"), kinds.count("calculated"), kinds.count("no-source")) == (10, 1, 3, 1)
    assert found.field_of("status") == "System.State"
    assert (found.sprints.no_sprint, found.sprints.depth) == ((PROJECT,), 10)


def test_the_three_effort_attributes_of_the_repository_file_each_say_their_unit_and_nothing_else_does():
    found = AzureDevOpsMapping.for_project(PROJECT)

    assert {name: a.unit for name, a in found.attributes.items() if a.unit} == {"estimated_effort": "hours", "actual_effort": "hours", "effort_to_complete": "hours"}


def test_a_project_that_estimates_in_story_points_says_so_and_loads(tmp_path):
    data = table()
    data["attributes"]["estimated_effort"] = {"kind": "field", "field": "Microsoft.VSTS.Scheduling.StoryPoints", "unit": "points"}
    path = tmp_path / "points.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    found = AzureDevOpsMapping.from_file(path)

    assert (found.attributes["estimated_effort"].unit, found.attributes["actual_effort"].unit) == ("points", "hours")


def test_an_effort_attribute_that_has_no_field_has_no_unit_and_loads(tmp_path):
    data = table()
    data["attributes"]["actual_effort"] = {"kind": "no-source"}  # a points project has no logged time to read
    path = tmp_path / "no_actual.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    assert AzureDevOpsMapping.from_file(path).attributes["actual_effort"].unit is None


def test_a_state_the_table_does_not_list_is_passed_on_as_azure_devops_spells_it():
    found = AzureDevOpsMapping.for_project(PROJECT)

    assert found.statuses.apply("  active ") == "in_progress"
    assert found.statuses.apply("Removed") == "Removed"
    assert not found.statuses.is_mapped("Removed")


def test_an_attribute_that_is_not_read_from_a_field_has_no_field_to_ask_for():
    with pytest.raises(AzureDevOpsError, match="reads variance from no field"):
        AzureDevOpsMapping.for_project(PROJECT).field_of("variance")


# ---- one file per project


@pytest.mark.parametrize(
    ("project", "name"),
    [("Field Service Portal", "field-service-portal.yaml"), ("  Customer_Portal 2!", "customer-portal-2.yaml"), ("ERP", "erp.yaml")],
)
def test_a_project_file_is_named_after_the_project_in_lower_case(project, name):
    assert file_name_of(project) == name


def test_two_projects_each_read_their_own_file_with_their_own_table_prefix_and_types(tmp_path):
    directory = folder(tmp_path, table(), another())

    first, second = AzureDevOpsMapping.for_project(PROJECT, directory), AzureDevOpsMapping.for_project(OTHER, directory)

    assert (first.id_prefix, second.id_prefix) == ("FSP", "CP")
    assert first.work_types == ("User Story", "Task", "Bug") and second.work_types == ("Product Backlog Item", "Bug")
    assert first.statuses.apply("Active") == "in_progress" and second.statuses.apply("Active") == "Active"  # not in the second project's table
    assert second.statuses.apply("Committed") == "in_progress" and first.statuses.apply("Committed") == "in_progress"
    assert second.statuses.apply("Closed") == "Closed" and first.statuses.apply("Closed") == "done"
    assert (second.sprints.no_sprint, second.sprints.depth) == ((OTHER, f"{OTHER}\\Icebox"), 3)


def test_a_project_with_no_file_is_refused_and_the_message_says_which_file_is_expected(tmp_path):
    with pytest.raises(AzureDevOpsError, match=f"no mapping file for {OTHER!r}") as caught:
        AzureDevOpsMapping.for_project(OTHER, folder(tmp_path, table()))

    assert str(tmp_path / "customer-portal-2.yaml") in str(caught.value)


def test_a_file_that_belongs_to_another_project_is_refused(tmp_path):
    (tmp_path / file_name_of(OTHER)).write_text(yaml.safe_dump(table()), encoding="utf-8")  # the Field Service Portal's content, named for the other project

    with pytest.raises(AzureDevOpsError, match=f"is the mapping of {PROJECT!r}, not of {OTHER!r}"):
        AzureDevOpsMapping.for_project(OTHER, tmp_path)


# ---- a file that cannot be trusted is refused, in words that say what to fix


def _drop(key):
    return lambda t: t.pop(key)


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (_drop("project"), "'project:' must name"),
        (lambda t: t.update(project="  "), "'project:' must name"),
        (_drop("id_prefix"), "'id_prefix:' must be"),
        (lambda t: t.update(id_prefix="f"), "'id_prefix:' must be"),
        (lambda t: t.update(id_prefix={"Field Service Portal": "FSP"}), "'id_prefix:' must be"),  # the old shape: one table for every project
        (_drop("work_types"), "'work_types:' must list"),
        (lambda t: t.update(work_types=[]), "'work_types:' must list"),
        (lambda t: t.update(work_types=["Task", 5]), "'work_types:' must list"),
        (_drop("statuses"), "'statuses:' table"),
        (lambda t: t.update(statuses=["not", "a", "table"]), "'statuses:' table"),
        (lambda t: t["statuses"].update(finished=["Done"]), "not one of P2's statuses"),
        (lambda t: t["statuses"].update(done=["Closed", "New"]), "under both"),
        (lambda t: t.update(sprints=["no"]), "'sprints:' may only set"),
        (lambda t: t.update(sprints={"rule": 1}), "'sprints:' may only set"),
        (lambda t: t.update(sprints={"no_sprint": "root"}), "no_sprint:' must list iteration paths"),
        (lambda t: t.update(sprints={"no_sprint": [""]}), "no_sprint:' must list iteration paths"),
        (lambda t: t.update(sprints={"depth": 0}), "depth:' must be a whole number from 1 to 20"),
        (lambda t: t.update(sprints={"depth": 21}), "depth:' must be a whole number from 1 to 20"),
        (lambda t: t.update(sprints={"depth": True}), "depth:' must be a whole number from 1 to 20"),
        (lambda t: t.update(sprints={"depth": "deep"}), "depth:' must be a whole number from 1 to 20"),
        (_drop("attributes"), "'attributes:' must list the 15"),
        (lambda t: t["attributes"].pop("variance"), "missing: variance"),
        (lambda t: t["attributes"].update(invented={"kind": "calculated"}), "not among the 15: invented"),
        (lambda t: t["attributes"].update(status={"kind": "field"}), "needs a field"),
        (lambda t: t["attributes"].update(variance={"kind": "calculated", "field": "System.Id"}), "must not name a field"),
        (lambda t: t["attributes"].update(variance={"kind": "guess"}), "needs a kind"),
        (lambda t: t.update(statuss={}), "not a setting of a mapping file: statuss"),
        (lambda t: t["attributes"].update(estimated_effort={"kind": "field", "field": "Microsoft.VSTS.Scheduling.OriginalEstimate"}), "estimated_effort is an amount of effort, so it needs a unit: hours or points"),
        (lambda t: t["attributes"].update(actual_effort={"kind": "field", "field": "Microsoft.VSTS.Scheduling.CompletedWork", "unit": "days"}), "actual_effort is an amount of effort, so it needs a unit: hours or points \\(got 'days'\\)"),
        (lambda t: t["attributes"].update(effort_to_complete={"kind": "field", "field": "Microsoft.VSTS.Scheduling.RemainingWork", "unit": ""}), "effort_to_complete is an amount of effort, so it needs a unit"),
        (lambda t: t["attributes"].update(task_id={"kind": "field", "field": "System.Id", "unit": "hours"}), "task_id is not an amount of effort, so it must not have a unit"),
        (lambda t: t["attributes"].update(variance={"kind": "calculated", "unit": "hours"}), "variance is not an amount of effort, so it must not have a unit"),
        (lambda t: t["attributes"].update(actual_effort={"kind": "no-source", "unit": "hours"}), "actual_effort is no-source, not read from a field, so it must not have a unit"),
    ],
)
def test_a_file_that_cannot_be_trusted_is_refused_in_azure_devops_words(tmp_path, change, message):
    data = table()
    change(data)
    path = tmp_path / "bad.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    with pytest.raises(AzureDevOpsError, match=message) as caught:
        AzureDevOpsMapping.from_file(path)

    assert str(path) in str(caught.value)  # every refusal says which file to fix


@pytest.mark.parametrize("text", ["project: [unclosed", ": : :", "- just\n- a list\n", "42"])
def test_a_file_that_is_not_a_table_of_settings_is_refused(tmp_path, text):
    path = tmp_path / "bad.yaml"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(AzureDevOpsError, match="not valid YAML|expected a table"):
        AzureDevOpsMapping.from_file(path)


def test_an_empty_file_is_refused_for_what_it_lacks(tmp_path):
    path = tmp_path / "empty.yaml"
    path.write_text("", encoding="utf-8")

    with pytest.raises(AzureDevOpsError, match="'project:' must name"):
        AzureDevOpsMapping.from_file(path)


def test_the_sprint_rules_may_be_left_out_and_then_the_project_root_means_no_sprint(tmp_path):
    data = table()
    del data["sprints"]
    path = tmp_path / "plain.yaml"
    path.write_text(yaml.safe_dump(data), encoding="utf-8")

    found = AzureDevOpsMapping.from_file(path)

    assert (found.sprints.no_sprint, found.sprints.depth) == ((PROJECT,), 10)


# ---- the settings that find the files


def test_the_settings_need_the_three_names_and_say_which_is_missing():
    with pytest.raises(AzureDevOpsError, match="AZURE_DEVOPS_PAT"):
        AzureDevOpsTrackerSettings.from_env({k: v for k, v in ENV.items() if k != "AZURE_DEVOPS_PAT"})


def test_each_project_in_the_settings_gets_its_own_file(tmp_path):
    directory = folder(tmp_path, table(), another())

    found = AzureDevOpsTrackerSettings.from_env({**ENV, "AZURE_DEVOPS_PROJECT": f"{PROJECT}, {OTHER}", "PM_AZURE_DEVOPS_MAPPING_DIR": str(directory)})

    assert found.projects == (PROJECT, OTHER)
    assert {p: m.id_prefix for p, m in found.mappings.items()} == {PROJECT: "FSP", OTHER: "CP"}


def test_a_project_without_a_file_is_refused_when_the_settings_are_read():
    with pytest.raises(AzureDevOpsError, match="no mapping file for 'Elsewhere'"):
        AzureDevOpsTrackerSettings.from_env({**ENV, "AZURE_DEVOPS_PROJECT": f"{PROJECT}, Elsewhere"})


def test_two_projects_may_not_share_an_id_prefix(tmp_path):
    directory = folder(tmp_path, table(), another(id_prefix="FSP"))

    with pytest.raises(AzureDevOpsError, match="share an id prefix"):
        AzureDevOpsTrackerSettings.from_env({**ENV, "AZURE_DEVOPS_PROJECT": f"{PROJECT}, {OTHER}", "PM_AZURE_DEVOPS_MAPPING_DIR": str(directory)})


def test_the_mapping_folder_can_be_moved_by_a_setting(tmp_path):
    with pytest.raises(AzureDevOpsError, match="no mapping file") as caught:
        AzureDevOpsTrackerSettings.from_env({**ENV, "PM_AZURE_DEVOPS_MAPPING_DIR": str(tmp_path)})

    assert str(Path(tmp_path)) in str(caught.value)


def test_the_token_is_not_shown_when_the_settings_are_printed():
    assert TOKEN not in repr(AzureDevOpsTrackerSettings.from_env(ENV))
