"""A simulated Azure DevOps for the tests of the Azure DevOps tracker and of the jobs that read it. Nothing here reaches a real one."""

from __future__ import annotations

import json
import re
from dataclasses import replace
from urllib.parse import unquote

import httpx

from pm.adapters.azure_devops_mapping import (
    AzureDevOpsMapping,
    AzureDevOpsStatusMap,
    AzureDevOpsTrackerSettings,
)
from pm.adapters.azure_devops_tracker import AzureDevOpsTracker

ORG = "https://dev.azure.example.invalid"
ORG_PATH = "/dt3"  # the organisation is part of the address, so the path of every request starts with it
PROJECT = "Field Service Portal"
TOKEN = "read-only-token-value"
TABLE = {
    "backlog": ["New"],
    "in_progress": ["Active"],
    "in_review": ["Resolved"],
    "blocked": ["Blocked"],
    "done": ["Closed"],
}
SPRINT_ONE = f"{PROJECT}\\Sprint 1"
ENV = {"AZURE_DEVOPS_ORG_URL": f"{ORG}{ORG_PATH}", "AZURE_DEVOPS_PAT": TOKEN, "AZURE_DEVOPS_PROJECT": PROJECT}


def work(number, state="New", title="A thing", assignee=None, iteration=PROJECT, created="2026-10-01T04:30:00.1234567Z", kind="Task", project=PROJECT, **extra):
    fields = {
        "System.TeamProject": project,
        "System.WorkItemType": kind,
        "System.Title": title,
        "System.State": state,
        "System.IterationPath": iteration,
        "System.CreatedDate": created,
        "System.AssignedTo": {"displayName": assignee[1], "uniqueName": assignee[0]} if assignee else None,
    }
    fields.update(extra)
    return {"id": number, "fields": {k: v for k, v in fields.items() if v is not None}}


def update(rev, when=None, state=None, **fields):
    changed = {} if when is None else {"System.ChangedDate": {"newValue": when}}
    if state:
        changed["System.State"] = {"newValue": state[1], **({"oldValue": state[0]} if state[0] is not None else {})}
    return {"rev": rev, "fields": {**changed, **fields}}


SPRINTS = {
    "name": PROJECT,
    "children": [
        {"name": "Sprint 1", "attributes": {"startDate": "2026-10-05T00:00:00Z", "finishDate": "2026-10-16T00:00:00Z"}},
        {"name": "Sprint 2", "attributes": {"startDate": "2026-10-19T00:00:00Z", "finishDate": "2026-10-30T00:00:00Z"}},
        {"name": "Someday"},
    ],
}


class FakeAzureDevOps:
    def __init__(self, items, *, updates=None, comments=None, sprints=SPRINTS, teams=None, fail=None, unseen=()):
        self.items = {w["id"]: w for w in items}
        self.unseen = set(unseen)  # work items the token cannot see: the query lists them, the batch read answers null
        self.updates = updates or {}
        self.comments = comments or {}
        self.sprints = sprints
        self.teams = teams  # None: the token may not read teams
        self.fail = fail or {}  # path fragment -> statuses to answer with, in order
        self.requests: list[httpx.Request] = []
        self.bodies: list[dict] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = unquote(request.url.path)
        assert path.startswith(ORG_PATH), path
        path = path[len(ORG_PATH) :]
        for fragment, statuses in self.fail.items():
            if fragment in path and statuses:
                return httpx.Response(statuses.pop(0), json={"message": "no"})
        params = request.url.params
        if request.method == "POST":
            body = json.loads(request.content)
            self.bodies.append(body)
            if path.endswith("/_apis/wit/wiql"):
                return httpx.Response(200, json={"workItems": [{"id": n} for n in sorted(self.items) if self.items[n]["fields"]["System.TeamProject"] == path.split("/")[1]]})
            if path == "/_apis/wit/workitemsbatch":
                return httpx.Response(200, json={"value": [None if n in self.unseen else self.items.get(n) for n in body["ids"]]})
            added = re.fullmatch(r"/[^/]+/_apis/wit/workItems/(\d+)/comments", path)
            if added:
                pages = self.comments.setdefault(int(added.group(1)), [[]])
                made = {"id": 900 + len(pages[-1]), "text": body["text"], "createdDate": "2026-10-20T05:00:00Z", "createdBy": {"uniqueName": "agent@example.invalid"}}
                pages[-1].append(made)
                return httpx.Response(200, json=made)
            return httpx.Response(404)
        match = re.fullmatch(r"/_apis/wit/workitems/(\d+)(/updates)?", path)
        if match:
            number = int(match.group(1))
            if number not in self.items:
                return httpx.Response(404, json={})
            if match.group(2):
                skip, top = int(params["$skip"]), int(params["$top"])
                return httpx.Response(200, json={"value": self.updates.get(number, [])[skip : skip + top]})
            return httpx.Response(200, json=self.items[number])
        match = re.fullmatch(r"/[^/]+/_apis/wit/workItems/(\d+)/comments", path)
        if match:
            pages = self.comments.get(int(match.group(1)), [[]])
            index = int(params.get("continuationToken", 0))
            body = {"comments": pages[index]}
            if index + 1 < len(pages):
                body["continuationToken"] = str(index + 1)
            return httpx.Response(200, json=body)
        if path.endswith("/_apis/wit/classificationnodes/iterations"):
            return httpx.Response(200, json=self.sprints) if self.sprints else httpx.Response(404, json={})
        if re.fullmatch(r"/_apis/projects/[^/]+/teams", path):
            return httpx.Response(200, json={"value": [{"id": t} for t in self.teams]}) if self.teams is not None else httpx.Response(403, json={})
        match = re.fullmatch(r"/_apis/projects/[^/]+/teams/([^/]+)/members", path)
        if match:
            return httpx.Response(200, json={"value": [{"identity": p} for p in self.teams[match.group(1)]]})
        return httpx.Response(404, json={})

    @property
    def writes(self):
        return [r for r in self.requests if r.method not in ("GET",) and not r.url.path.endswith(("/wiql", "/workitemsbatch"))]


def settings(**kw):
    """The settings the tests read with: the project's real mapping file, but with a small state table the tests know by heart."""
    real = AzureDevOpsMapping.for_project(PROJECT)
    return AzureDevOpsTrackerSettings(
        organization_url=f"{ORG}{ORG_PATH}",
        token=TOKEN,
        projects=(PROJECT,),
        mappings={PROJECT: replace(real, statuses=AzureDevOpsStatusMap(TABLE))},
        timezone="Asia/Colombo",
        **kw,
    )


def tracker(fake, *, clock=None, slept=None, **kw):
    return AzureDevOpsTracker(
        settings(**kw), transport=httpx.MockTransport(fake), sleep=(slept.append if slept is not None else (lambda s: None)), clock=clock or (lambda: 0.0)
    )
