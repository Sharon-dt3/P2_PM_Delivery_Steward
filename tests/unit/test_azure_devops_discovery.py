"""An instance for any Azure DevOps project, with nothing written by hand. A stand-in Azure DevOps and temporary folders only."""

from __future__ import annotations

import json

import httpx
import pytest

from pm import azure_devops_discovery as discovery
from pm.adapters.azure_devops_mapping import AzureDevOpsError, AzureDevOpsMapping

ENV = {"AZURE_DEVOPS_ORG_URL": "https://dev.azure.test/org", "AZURE_DEVOPS_PAT": "stand-in-token"}


def answers(projects=(), types=("Epic", "User Story", "Task", "Bug", "Issue"), status=200):
    asked: list[httpx.Request] = []

    def reply(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if status != 200:
            return httpx.Response(status, text="no")
        if request.url.path.endswith("/workitemtypes"):
            return httpx.Response(200, json={"value": [{"name": name} for name in types]})
        skip, top = int(request.url.params["$skip"]), int(request.url.params["$top"])
        return httpx.Response(200, json={"value": list(projects)[skip:skip + top]})

    return httpx.MockTransport(reply), asked


def test_every_project_is_listed_past_the_first_page_except_one_being_deleted():
    projects = [{"name": f"Project {n:03}", "state": "wellFormed"} for n in range(discovery.PAGE + 1)]
    projects.append({"name": "Going", "state": "deleting"})
    transport, asked = answers(projects)

    found = discovery.list_projects(ENV, transport=transport)

    assert len(found) == discovery.PAGE + 1 and "Going" not in found
    assert {request.method for request in asked} == {"GET"}


def test_a_refused_token_says_so_and_shows_neither_token_nor_address():
    transport, _ = answers(status=401)

    with pytest.raises(AzureDevOpsError) as refused:
        discovery.list_projects(ENV, transport=transport)

    assert "401" in str(refused.value)
    assert "stand-in-token" not in str(refused.value) and "dev.azure.test" not in str(refused.value)


def test_the_list_is_written_for_deb(tmp_path):
    discovery.write_project_list(["Claims Portal"], tmp_path / "data" / "ado_projects.json")

    written = json.loads((tmp_path / "data" / "ado_projects.json").read_text())
    assert written["projects"] == [{"key": "Claims Portal", "name": "Claims Portal"}]
    assert [p.name for p in (tmp_path / "data").iterdir()] == ["ado_projects.json"]


@pytest.mark.parametrize(
    "project, prefix",
    [("Field Service Portal", "FSP"), ("Claims", "CLAI"), ("2024 7", "ADO"), ("X", "ADO"), ("A B C D E F G H I J K L", "ABCDEFGHIJ")],
)
def test_the_id_prefix_is_always_one_the_reader_accepts(project, prefix):
    assert discovery.id_prefix(project) == prefix


@pytest.mark.parametrize(
    "types, read",
    [
        (("Epic", "User Story", "Task", "Bug", "Issue"), ["User Story", "Task", "Bug"]),
        (("Product Backlog Item", "Task", "Bug"), ["Product Backlog Item", "Task", "Bug"]),
        (("Requirement", "Task", "Bug", "Issue"), ["Requirement", "Task", "Bug"]),
        (("Epic", "Issue", "Task"), ["Issue", "Task"]),
    ],
)
def test_each_process_has_its_own_work_item_types_read(tmp_path, types, read):
    transport, _ = answers(types=types)
    environ = {**ENV, "AZURE_DEVOPS_PROJECT": "Claims Portal"}

    discovery.ensure_mapping(tmp_path, environ, committed=tmp_path / "none", transport=transport)

    mapping = AzureDevOpsMapping.for_project("Claims Portal", environ[discovery.MAPPING_DIR_SETTING])
    assert list(mapping.work_types) == read
    assert mapping.id_prefix == "CP"
    assert mapping.sprint_of("Claims Portal") == "none"


def test_a_mapping_once_written_is_kept_as_a_person_left_it(tmp_path):
    transport, asked = answers()
    environ = {**ENV, "AZURE_DEVOPS_PROJECT": "Claims Portal"}
    discovery.ensure_mapping(tmp_path, environ, committed=tmp_path / "none", transport=transport)
    own = tmp_path / "config" / "azure_devops" / "claims-portal.yaml"
    own.write_text(own.read_text() + "# mine\n")

    discovery.ensure_mapping(tmp_path, environ, committed=tmp_path / "none", transport=transport)

    assert own.read_text().endswith("# mine\n") and len(asked) == 1


def test_a_project_with_a_committed_mapping_uses_it_and_asks_nothing(tmp_path):
    transport, asked = answers()
    environ = {**ENV, "AZURE_DEVOPS_PROJECT": "Field Service Portal"}

    discovery.ensure_mapping(tmp_path, environ, transport=transport)

    assert environ[discovery.MAPPING_DIR_SETTING] == str(discovery.DEFAULT_MAPPING_DIR)
    assert asked == [] and not (tmp_path / "config").exists()


@pytest.mark.parametrize("named", ["", "One,Two"])
def test_an_instance_reads_exactly_one_project(tmp_path, named):
    with pytest.raises(AzureDevOpsError, match="exactly one"):
        discovery.ensure_mapping(tmp_path, {**ENV, "AZURE_DEVOPS_PROJECT": named})
