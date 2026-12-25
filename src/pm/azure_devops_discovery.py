"""What lets an instance be made for any Azure DevOps project with nothing written by hand: the organisation's list of projects, for DEB, and the mapping
file of a project that has none of its own (config/azure_devops_default.yaml filled with the project's name, id prefix and work item types).

Every request is a GET with the read-only token. Neither the token nor the address is ever part of a message.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Mapping, MutableMapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import yaml

from pm.adapters.azure_devops_mapping import (
    DEFAULT_MAPPING_DIR,
    AzureDevOpsError,
    AzureDevOpsMapping,
    file_name_of,
)
from pm.adapters.read_http import send_with_retries

API_VERSION = "7.1"
PAGE = 100
DEFAULT_MAPPING = Path(__file__).resolve().parents[2] / "config" / "azure_devops_default.yaml"
MAPPING_DIR_SETTING = "PM_AZURE_DEVOPS_MAPPING_DIR"
INSTANCE_MAPPINGS = Path("config") / "azure_devops"  # in the instance's folder
# The type a process plans in, one of these; tasks and bugs are items beside it where the project has them.
PLANNED_AS = ("User Story", "Product Backlog Item", "Requirement", "Issue")
BESIDE = ("Task", "Bug")
NO_PREFIX = "ADO"


def _get(env: Mapping[str, str], path: str, params: dict[str, Any], transport: httpx.BaseTransport | None) -> dict[str, Any]:
    address, token = (env.get("AZURE_DEVOPS_ORG_URL") or "").strip().rstrip("/"), (env.get("AZURE_DEVOPS_PAT") or "").strip()
    if not address or not token:
        raise AzureDevOpsError("AZURE_DEVOPS_ORG_URL and AZURE_DEVOPS_PAT are needed to read Azure DevOps")
    with httpx.Client(base_url=address, auth=("", token), timeout=30, transport=transport) as http:
        reply = send_with_retries(
            http, "GET", path, params={"api-version": API_VERSION, **params}, json=None, sleep=time.sleep,
            unreachable=lambda exc: AzureDevOpsError(f"could not reach Azure DevOps ({type(exc).__name__})"),
        )
    if reply.status_code != 200:  # a refused token is answered 401, or 203 with a sign-in page
        raise AzureDevOpsError(f"Azure DevOps answered HTTP {reply.status_code} on GET {path}; check the token and what it may read")
    try:
        return reply.json()
    except ValueError:
        raise AzureDevOpsError(f"Azure DevOps did not answer GET {path} with the expected JSON") from None


def list_projects(env: Mapping[str, str], *, transport: httpx.BaseTransport | None = None) -> list[str]:
    """Every project of the organisation the token may see, by name, leaving out one still being made or deleted."""
    found: list[str] = []
    skip = 0
    while True:
        page = _get(env, "/_apis/projects", {"$top": PAGE, "$skip": skip}, transport).get("value", [])
        found.extend(str(each["name"]) for each in page if each.get("state", "wellFormed") == "wellFormed")
        if len(page) < PAGE:
            return sorted(found, key=str.lower)
        skip += PAGE


def write_project_list(names: list[str], path: Path) -> None:
    """The list DEB reads. Written whole or not at all."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content = {"exported_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "projects": [{"key": name, "name": name} for name in names]}
    partly = path.with_name(path.name + ".partly")
    partly.write_text(json.dumps(content, indent=2), encoding="utf-8")
    os.replace(partly, path)


def id_prefix(project: str) -> str:
    """The prefix of a project's item ids: the first letters of its words (Field Service Portal -> FSP), or the start of its one word."""
    words = re.findall(r"[A-Za-z0-9]+", project)
    made = "".join(word[0] for word in words) if len(words) > 1 else "".join(words)[:4]
    made = made.upper().lstrip("0123456789")[:10]
    return made if len(made) >= 2 else NO_PREFIX


def work_types(env: Mapping[str, str], project: str, *, transport: httpx.BaseTransport | None = None) -> list[str]:
    reply = _get(env, f"/{quote(project, safe='')}/_apis/wit/workitemtypes", {}, transport)
    held = {str(each.get("name")) for each in reply.get("value", [])}
    planned = [name for name in PLANNED_AS if name in held][:1]
    found = planned + [name for name in BESIDE if name in held]
    if not found:
        raise AzureDevOpsError(f"{project} has no work item type this agent knows ({', '.join(PLANNED_AS + BESIDE)}); give it its own mapping file")
    return found


def default_mapping(env: Mapping[str, str], project: str, *, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    shared = yaml.safe_load(DEFAULT_MAPPING.read_text(encoding="utf-8"))
    return {
        "project": project,
        "id_prefix": id_prefix(project),
        "work_types": work_types(env, project, transport=transport),
        "statuses": shared["statuses"],
        "sprints": {"no_sprint": [project], "depth": 10},
        "attributes": shared["attributes"],
    }


def ensure_mapping(
    folder: Path, environ: MutableMapping[str, str], *, committed: Path = DEFAULT_MAPPING_DIR, transport: httpx.BaseTransport | None = None,
) -> None:
    """Point the instance in `folder` at a mapping file for its one project: the committed one where the project has one, or else its own, written the
    first time and kept (a person may edit it)."""
    project = (environ.get("AZURE_DEVOPS_PROJECT") or "").strip()
    if not project or "," in project:
        raise AzureDevOpsError("an instance reads one Azure DevOps project: AZURE_DEVOPS_PROJECT must name exactly one")
    name = file_name_of(project)
    if (committed / name).is_file():
        environ[MAPPING_DIR_SETTING] = str(committed)
        return
    own = folder / INSTANCE_MAPPINGS / name
    if not own.is_file():
        content = default_mapping(environ, project, transport=transport)
        own.parent.mkdir(parents=True, exist_ok=True)
        note = f"# Written for {project} when its agent was made (pm.azure_devops_discovery). Change it freely; it is not written again.\n"
        partly = own.with_name(own.name + ".partly")
        partly.write_text(note + yaml.safe_dump(content, sort_keys=False), encoding="utf-8")
        AzureDevOpsMapping.from_file(partly)  # refuses in words what the reader could not read
        os.replace(partly, own)
    environ[MAPPING_DIR_SETTING] = str(own.parent)
