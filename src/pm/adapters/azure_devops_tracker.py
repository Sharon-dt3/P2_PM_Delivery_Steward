"""Azure DevOps Services as the delivery tracker (PM-04's interface, EN-02). Read, and comment where the operator allows it.

Same narrow interface as TrackerMock and JiraTracker (pm.adapters.tracker.Tracker): items, one item, comments, transition history, sprints and the roster. Nothing
past it knows Azure DevOps. Reading uses GET, except the two that Azure DevOps only offers as a POST although they only read: a WIQL query (`wit/wiql`) and a batch
read of work items (`wit/workitemsbatch`). The one write is a comment on a work item, and only in the projects named in PM_AZURE_DEVOPS_COMMENT_PROJECTS; with none
named it writes nothing. It never creates, edits or moves anything: create_item() and transition() raise TrackerReadOnlyError. It signs in with AZURE_DEVOPS_PAT,
never with the loader's token; writing a comment needs that token to have Work Items (read and write).

STATUS: written against Azure DevOps REST 7.1's documented shapes and tested against a simulated Azure DevOps. scripts/check_azure_devops_tracker.py is the
read-only check to run against the real one first. The assumptions that could be wrong:

  1. `POST {project}/_apis/wit/wiql` returns {"workItems": [{"id": n}]} for a query on [System.TeamProject] = @project and the work item types in the mapping.
  2. `POST _apis/wit/workitemsbatch` with only "ids" returns every field of up to 200 items as {"value": [{"id", "fields"}]}. P2 asks for no named field, so a field
     the project's process does not have cannot make the read fail.
  3. `System.AssignedTo` is an identity ({displayName, uniqueName, ...}); `uniqueName` (the sign-in address) is the person's id in P2.
  4. `GET _apis/wit/workitems/{id}/updates` lists each edit with the fields it changed as {oldValue, newValue}; the moment of an edit is System.ChangedDate's new
     value, because the latest edit's own revisedDate may be a far-future placeholder (9999-01-01).
  5. `GET {project}/_apis/wit/classificationnodes/iterations?$depth=` lists the sprints (iterations) with their startDate and finishDate.
  6. A personal access token is sent as basic credentials with an empty user name. A refused token may come back as HTTP 203 with a sign-in page.

MAPPING. Each project has its own file, config/azure_devops/<project>.yaml (docs/azure_devops_mapping.md): its id prefix, work item types, states, sprint rules and the
fields of the PRD's 15 attributes. Two projects may use different processes.

STATUSES. P2 knows five: backlog, in_progress, blocked, in_review, done. An Azure DevOps state is mapped to one of them ONLY by the explicit table in the project's
mapping file. A state the table does not list is passed on exactly as Azure DevOps spells it, and the snapshot then shows it as UNMAPPED with that raw value. The same
table is applied to the history.

IDS. Azure DevOps ids are bare numbers. P2 writes an item as <prefix>-<number> (FSP-1234), the prefix coming from the project's mapping file, so the places that find an
item id in text work as they do for Jira.

What it cannot say, and says so:
  * Items belong to the sprint (iteration) named in System.IterationPath. An item in a path the mapping lists under `sprints: no_sprint` (by default the project's root)
    is in the sprint "none". A sprint with no start and finish date is not listed (P2's Sprint needs both).
  * `blocked_since` and `done_at` are the day of the item's last state change (or its closing), in the project's timezone, read from the item itself, so no history is
    read per item for them. The full history is read, per item, only when it is asked for.
  * The roster is the owners of items plus the members of the project's teams, when the token may read teams; without that permission it is the owners alone.
"""

from __future__ import annotations

import functools
import html
import json
import logging
import re
import time as _time
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx

from pm.adapters.azure_devops_attributes import (
    Quantity,
    Resolved,
    person_of,
    resolve_attributes,
)
from pm.adapters.azure_devops_mapping import (
    ATTRIBUTES,
    FIELD,
    AzureDevOpsError,
    AzureDevOpsTrackerSettings,
)
from pm.adapters.read_http import send_with_retries
from pm.adapters.tracker import (
    Assignee,
    ItemComment,
    ItemFilter,
    ItemNotFoundError,
    Sprint,
    StatusMove,
    Tracker,
    TrackerItem,
    TrackerReadOnlyError,
    TransitionRecord,
)

logger = logging.getLogger(__name__)

API_VERSION = "7.1"
COMMENTS_API_VERSION = "7.1-preview.4"  # Azure DevOps still lists comments as a preview
BATCH = 200
UPDATES_PAGE = 200
FAR_FUTURE_YEAR = 9000  # Azure DevOps uses 9999-01-01 for "no later revision"

PROJECT, CREATED = "System.TeamProject", "System.CreatedDate"
CHANGED, STATE_CHANGED, CLOSED = "System.ChangedDate", "Microsoft.VSTS.Common.StateChangeDate", "Microsoft.VSTS.Common.ClosedDate"


class _NotFound(AzureDevOpsError):
    def __init__(self, path: str) -> None:
        super().__init__(f"Azure DevOps did not find {path} (HTTP 404)")


class _Forbidden(AzureDevOpsError):
    def __init__(self, path: str) -> None:
        super().__init__(f"Azure DevOps refused access (HTTP 403) on {path}. The token cannot read this.")


def parse_ado_time(text: str) -> datetime:
    """Azure DevOps writes 2026-10-22T08:15:00.1234567Z, seven fractional digits, which Python cannot read as it is."""
    value = text.strip().replace("Z", "+00:00")
    if "." in value:
        head, rest = value.split(".", 1)
        match = re.match(r"(\d+)(.*)$", rest)
        if match is None:
            raise ValueError(f"{text!r} is not an Azure DevOps timestamp")
        value = f"{head}.{match.group(1)[:6].ljust(6, '0')}{match.group(2)}"
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def comment_text(body: Any) -> str:
    """A comment is stored as HTML; this is its plain text."""
    lines = re.sub(r"<br\s*/?>", "\n", str(body or ""))
    return html.unescape(re.sub(r"<[^>]+>", "", lines)).strip()


def comment_html(body: str) -> str:
    """Plain words as the HTML Azure DevOps stores, so that comment_text() reads back what was written."""
    return html.escape(body, quote=False).replace("\n", "<br>")


def _literal(text: str) -> str:
    return text.replace("'", "''")


def _reads_azure_devops(method):
    """Azure DevOps answered, but not in the shape this reader expects (a field or list that is not there, a date that is not one): say so in an AzureDevOpsError
    that names what was missing, instead of letting a bare KeyError reach the caller. The message carries the kind of problem and the name of what was missing, never
    an address or a token."""

    @functools.wraps(method)
    def read(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except (KeyError, TypeError, ValueError, AttributeError, IndexError) as exc:
            raise AzureDevOpsError(f"Azure DevOps' reply was not in the expected shape ({type(exc).__name__}: {exc})") from None

    return read


class AzureDevOpsTracker(Tracker):
    writable = False

    def __init__(
        self,
        settings: AzureDevOpsTrackerSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = _time.sleep,
        clock: Callable[[], float] = _time.monotonic,
    ) -> None:
        self._s = settings
        self._maps = settings.mappings  # one mapping file per project
        self._zone = ZoneInfo(settings.timezone)
        self._http = httpx.Client(base_url=settings.organization_url, auth=("", settings.token), timeout=30, transport=transport)
        self._sleep, self._clock = sleep, clock
        self._project_of = {self._maps[p].id_prefix: p for p in settings.projects}  # only the projects P2 is set to read
        self._loaded_at: float | None = None
        self._items: dict[str, TrackerItem] = {}
        self._raw_state: dict[str, str] = {}
        self._owners: dict[str, str] = {}  # person id -> the name Azure DevOps shows on the items that person owns
        self._coverage: dict[str, dict[str, int]] = {}  # project -> attribute -> how many of its items carry the attribute's field
        self._sprints: tuple[float, list[Sprint]] | None = None
        self._people: tuple[float, list[Assignee]] | None = None
        self._single: dict[str, tuple[float, TrackerItem]] = {}
        self._moves: dict[str, tuple[float, list[TransitionRecord]]] = {}
        self.roster_note: str | None = None  # why team members could not be added to the roster, when they could not

    # ---- the HTTP part

    def _request(self, method: str, path: str, params: dict[str, Any] | None = None, json: Any = None) -> Any:
        response = send_with_retries(
            self._http,
            method,
            path,
            params={"api-version": API_VERSION, **(params or {})},
            json=json,
            sleep=self._sleep,
            unreachable=lambda exc: AzureDevOpsError(f"could not reach Azure DevOps ({type(exc).__name__}) on {method} {path}"),
        )
        if response.status_code in (401, 203):  # a refused token may be answered 203 with a sign-in page
            raise AzureDevOpsError(f"Azure DevOps rejected the credentials (HTTP {response.status_code}). Check AZURE_DEVOPS_PAT, and that the token has not expired.")
        if response.status_code == 403:
            raise _Forbidden(path)
        if response.status_code == 404:
            raise _NotFound(path)
        if response.status_code >= 400:
            raise AzureDevOpsError(f"Azure DevOps answered HTTP {response.status_code} on {method} {path}")
        try:
            return response.json()
        except ValueError:
            raise AzureDevOpsError(f"Azure DevOps did not answer {method} {path} with the expected JSON") from None

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._request("GET", path, params)

    def _fresh(self, loaded_at: float | None) -> bool:
        return loaded_at is not None and (self._clock() - loaded_at) < self._s.cache_seconds

    @staticmethod
    def _in(project: str) -> str:
        return f"/{quote(project, safe='')}/_apis"

    # ---- ids

    def project_keys(self) -> tuple[str, ...]:
        """The prefixes of the item ids P2 reads (FSP for FSP-1234), so item ids are found the same way as for Jira (pm.item_keys)."""
        return tuple(sorted(self._maps[p].id_prefix for p in self._s.projects))

    def item_url(self, item_id: str) -> str:
        """The address of an item's page in Azure DevOps, for writing its id as a link in a post."""
        project, number = self._parse(item_id)
        return f"{self._s.organization_url}/{quote(project, safe='')}/_workitems/edit/{number}"

    def _parse(self, item_id: str) -> tuple[str, int]:
        prefix, _, digits = item_id.rpartition("-")
        project = self._project_of.get(prefix)
        if project is None or not digits.isdigit():
            raise ItemNotFoundError(item_id)
        return project, int(digits)

    # ---- turning Azure DevOps' shapes into P2's

    def _day(self, moment: datetime) -> str:
        return moment.astimezone(self._zone).date().isoformat()

    def _field(self, project: str, fields: dict[str, Any], attribute: str) -> Any:
        return fields.get(self._maps[project].field_of(attribute))

    def _sprint_of(self, project: str, fields: dict[str, Any]) -> str:
        return self._maps[project].sprint_of(self._field(project, fields, "sprint_no"))

    def _build(self, raw: dict[str, Any]) -> TrackerItem:
        fields = raw["fields"]
        project = str(fields[PROJECT])
        mapping = self._maps[project]
        state = str(self._field(project, fields, "status") or "")
        status = mapping.statuses.apply(state)
        created = parse_ado_time(fields[CREATED])
        last_move = parse_ado_time(fields[STATE_CHANGED]) if fields.get(STATE_CHANGED) else created
        closed = parse_ado_time(fields[CLOSED]) if fields.get(CLOSED) else last_move
        owner = person_of(self._field(project, fields, "assigned_to"))
        return TrackerItem(
            id=f"{mapping.id_prefix}-{int(raw['id'])}",
            title=str(self._field(project, fields, "task_description") or "").strip(),
            status=status,
            sprint_id=self._sprint_of(project, fields),
            assignee_id=owner[0] if owner else None,
            created_at=self._day(created),
            blocked_since=self._day(last_move) if status == "blocked" else None,
            source_message_id=None,
            status_label=state,
            done_at=self._day(closed) if status == "done" else None,
        )

    def _count_attributes(self, project: str, fields: dict[str, Any]) -> None:
        found = self._coverage.setdefault(project, {})
        for attribute in ATTRIBUTES:
            if self._maps[project].attributes[attribute].kind == FIELD and fields.get(self._maps[project].field_of(attribute)) not in (None, "", []):
                found[attribute] = found.get(attribute, 0) + 1

    # ---- reading Azure DevOps

    def _ids_in(self, project: str) -> list[int]:
        types = ", ".join(f"'{_literal(t)}'" for t in self._maps[project].work_types)
        query = f"SELECT [System.Id] FROM WorkItems WHERE [System.TeamProject] = @project AND [System.WorkItemType] IN ({types}) ORDER BY [System.Id]"
        return [int(w["id"]) for w in self._request("POST", f"{self._in(project)}/wit/wiql", json={"query": query})["workItems"]]

    def _batch(self, ids: list[int]) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = []
        for start in range(0, len(ids), BATCH):
            reply = self._request("POST", "/_apis/wit/workitemsbatch", json={"ids": ids[start : start + BATCH], "errorPolicy": "Omit"})
            found += [w for w in reply["value"] if w]  # an id the token cannot see comes back null
        return found

    def _load(self) -> None:
        if self._fresh(self._loaded_at):
            return
        items: dict[str, TrackerItem] = {}
        raw_state: dict[str, str] = {}
        owners: dict[str, str] = {}
        self._coverage = {}
        for project in self._s.projects:
            for raw in self._batch(self._ids_in(project)):
                if len(items) >= self._s.max_items:
                    raise AzureDevOpsError(f"more than {self._s.max_items} work items in {', '.join(self._s.projects)}; narrow AZURE_DEVOPS_PROJECT or work_types")
                item = self._build(raw)
                items[item.id] = item
                raw_state[item.id] = item.status_label or ""
                owner = person_of(self._field(project, raw["fields"], "assigned_to"))
                if owner:
                    owners[owner[0]] = owner[1]
                self._count_attributes(project, {**raw["fields"], "System.Id": raw["id"]})  # the id sits beside the fields in a work item, not among them
        self._items, self._raw_state, self._owners, self._loaded_at = items, raw_state, owners, self._clock()

    def _one(self, item_id: str) -> TrackerItem:
        """One item. Uses the whole-project read when that is fresh; otherwise asks for this one work item only, so approving a single proposal never waits for
        every work item in every project to be read."""
        if self._fresh(self._loaded_at) and item_id in self._items:
            return self._items[item_id]
        cached = self._single.get(item_id)
        if cached and self._fresh(cached[0]):
            return cached[1]
        item = self._build(self._raw(item_id))
        self._single[item_id] = (self._clock(), item)
        return item

    def _raw(self, item_id: str) -> dict[str, Any]:
        """The work item as Azure DevOps returns it, every field. Not found when there is none, or when it belongs to a project P2 does not read."""
        _, number = self._parse(item_id)
        try:
            raw = self._get(f"/_apis/wit/workitems/{number}")
        except _NotFound:
            raise ItemNotFoundError(item_id) from None
        if raw["fields"].get(PROJECT) not in self._s.projects:
            raise ItemNotFoundError(item_id)
        return raw

    def _updates(self, number: int) -> list[dict[str, Any]]:
        updates: list[dict[str, Any]] = []
        while True:
            page = self._get(f"/_apis/wit/workitems/{number}/updates", {"$top": UPDATES_PAGE, "$skip": len(updates)})["value"]
            updates += page
            if len(page) < UPDATES_PAGE:
                return updates

    @staticmethod
    def _moment_of(update: dict[str, Any]) -> datetime | None:
        changed = (update.get("fields") or {}).get(CHANGED) or {}
        for candidate in (changed.get("newValue"), update.get("revisedDate")):
            if candidate:
                moment = parse_ado_time(str(candidate))
                if moment.year < FAR_FUTURE_YEAR:
                    return moment
        return None

    def _moves_of(self, item_id: str, updates: list[dict[str, Any]]) -> list[TransitionRecord]:
        project, _ = self._parse(item_id)
        mapping = self._maps[project]
        moves: list[TransitionRecord] = []
        for update in sorted(updates, key=lambda u: int(u.get("rev", 0))):
            change = (update.get("fields") or {}).get(mapping.field_of("status"))
            if not change or change.get("oldValue") is None:  # an item's first state is its creation, not a move
                continue
            moment = self._moment_of(update)
            if moment is None:
                logger.warning("azure_devops_move_undated item=%s rev=%s", item_id, update.get("rev"))
                continue
            before, after = str(change["oldValue"]), str(change.get("newValue") or "")
            moves.append(
                TransitionRecord(
                    item_id=item_id,
                    from_status=mapping.statuses.apply(before),
                    to_status=mapping.statuses.apply(after),
                    changed_at=moment.astimezone(timezone.utc).isoformat(),
                    from_label=before,
                    to_label=after,
                )
            )
        return moves

    # ---- the Tracker interface

    @_reads_azure_devops
    def list_items(self, item_filter: ItemFilter | None = None) -> list[TrackerItem]:
        self._load()
        f = item_filter or ItemFilter()
        return [
            i
            for i in self._items.values()
            if (f.sprint_id is None or i.sprint_id == f.sprint_id)
            and (f.assignee_id is None or i.assignee_id == f.assignee_id)
            and (f.status is None or i.status == f.status)
            and (not f.unassigned_only or i.assignee_id is None)
        ]

    @_reads_azure_devops
    def get_item(self, item_id: str) -> TrackerItem:
        return self._one(item_id)

    @_reads_azure_devops
    def list_comments(self, item_id: str) -> list[ItemComment]:
        self._one(item_id)
        project, number = self._parse(item_id)
        comments: list[ItemComment] = []
        token: str | None = None
        while True:
            params: dict[str, Any] = {"api-version": COMMENTS_API_VERSION, "order": "asc", "$top": 200}
            if token:
                params["continuationToken"] = token
            try:
                page = self._get(f"{self._in(project)}/wit/workItems/{number}/comments", params)
            except _NotFound:
                raise ItemNotFoundError(item_id) from None
            for c in page.get("comments", []):
                author = person_of(c.get("createdBy"))
                comments.append(
                    ItemComment(
                        id=int(c["id"]),
                        item_id=item_id,
                        author_id=author[0] if author else None,
                        body=comment_text(c.get("text")),
                        tags=[],
                        created_at=parse_ado_time(c["createdDate"]).astimezone(timezone.utc).isoformat(),
                    )
                )
            token = page.get("continuationToken")
            if not token:
                return sorted(comments, key=lambda c: (c.created_at, c.id))

    @_reads_azure_devops
    def list_transitions(self, item_id: str) -> list[TransitionRecord]:
        self._one(item_id)
        cached = self._moves.get(item_id)
        if cached and self._fresh(cached[0]):
            return list(cached[1])
        _, number = self._parse(item_id)
        moves = self._moves_of(item_id, self._updates(number))
        self._moves[item_id] = (self._clock(), moves)
        return list(moves)

    def _sprints_of(self, project: str) -> list[Sprint]:
        try:
            root = self._get(f"{self._in(project)}/wit/classificationnodes/iterations", {"$depth": self._maps[project].sprints.depth})
        except _NotFound:  # a project with no iteration tree has no sprints to list
            return []
        found: list[Sprint] = []

        def walk(node: dict[str, Any], path: str) -> None:
            attributes = node.get("attributes") or {}
            if attributes.get("startDate") and attributes.get("finishDate"):
                found.append(
                    Sprint(id=path, display_name=str(node["name"]), start_date=date.fromisoformat(str(attributes["startDate"])[:10]).isoformat(),
                           end_date=date.fromisoformat(str(attributes["finishDate"])[:10]).isoformat())
                )
            for child in node.get("children") or []:
                walk(child, f"{path}\\{child['name']}")

        walk(root, str(root["name"]))
        return found

    @_reads_azure_devops
    def list_sprints(self) -> list[Sprint]:
        if self._sprints and self._fresh(self._sprints[0]):
            return list(self._sprints[1])
        found = [s for project in self._s.projects for s in self._sprints_of(project)]
        result = sorted(found, key=lambda s: (s.start_date, s.id))
        self._sprints = (self._clock(), result)
        return list(result)

    def _team_members(self, project: str) -> dict[str, str]:
        members: dict[str, str] = {}
        teams = f"/_apis/projects/{quote(project, safe='')}/teams"
        for team in self._get(teams)["value"]:
            reply = self._get(f"{teams}/{team['id']}/members")
            for member in reply["value"]:
                person = person_of(member.get("identity"))
                if person:
                    members[person[0]] = person[1]
        return members

    @_reads_azure_devops
    def list_assignees(self) -> list[Assignee]:
        """Everyone P2 may need to name: the owners of items, by the name Azure DevOps shows on the item, and the members of the projects' teams when the token may read
        teams. Without that permission the roster is the owners alone, and `roster_note` says so. A person in both groups is named as the team lists them."""
        if self._people and self._fresh(self._people[0]):
            return list(self._people[1])
        self._load()
        named = dict(self._owners)
        self.roster_note = None
        for project in self._s.projects:
            try:
                named.update(self._team_members(project))
            except (_Forbidden, _NotFound):
                self.roster_note = "the token may not read teams, so the roster is the people who own items"
        result = sorted((Assignee(id=person, display_name=name) for person, name in named.items()), key=lambda a: a.id)
        self._people = (self._clock(), result)
        return list(result)

    @_reads_azure_devops
    def status_names_in_use(self) -> dict[str, dict[str, int]]:
        """For each project, how many items sit in each Azure DevOps state, by the name Azure DevOps gives it (before the mapping), most common first. For checking which
        states each project's table covers."""
        self._load()
        counts: dict[str, dict[str, int]] = {project: {} for project in self._s.projects}
        for item_id, name in self._raw_state.items():
            per_state = counts[self._parse(item_id)[0]]
            per_state[name] = per_state.get(name, 0) + 1
        return {project: dict(sorted(per.items(), key=lambda kv: (-kv[1], kv[0]))) for project, per in counts.items()}

    @_reads_azure_devops
    def attribute_coverage(self) -> dict[str, dict[str, int | None]]:
        """For each project and each of the 15 attributes: how many of its items carry the field the attribute is read from, or None when it is not read from a field.
        For the check script."""
        self._load()
        return {
            project: {a: (self._coverage.get(project, {}).get(a, 0) if self._maps[project].attributes[a].kind == FIELD else None) for a in ATTRIBUTES}
            for project in self._s.projects
        }

    @_reads_azure_devops
    def attributes_of(self, item_id: str, *, capacity: Quantity | None = None) -> dict[str, Resolved]:
        """The PRD's 15 attributes of one work item, each with its value, its source and, when it has none, why (pm.adapters.azure_devops_attributes). `capacity` is the
        person's capacity for the item's sprint from configuration, with its unit, when there is any."""
        project, _ = self._parse(item_id)
        return resolve_attributes(self._maps[project], self._raw(item_id), capacity=capacity)

    # ---- writes: a comment, in the projects the operator named; nothing else

    def refusal(self, kind: str, item_id: str | None) -> str | None:
        allowed = self._s.comment_projects
        if not allowed:
            return None  # nothing may be written: each write says so itself
        if kind != "comment":
            return "only comments can be written to Azure DevOps: a new item is not created from here"
        project = self._project_of.get((item_id or "").rpartition("-")[0])
        return None if project in allowed else f"comments are not allowed on {item_id}: its Azure DevOps project is not one that may be written to"

    def can_write(self, kind: str, item_id: str | None) -> bool:
        """Azure DevOps is only read, except for a comment in a project the operator named."""
        return bool(self._s.comment_projects) and self.refusal(kind, item_id) is None

    @_reads_azure_devops
    def add_comment(self, item_id: str, body: str, tags: list[str] | None = None) -> ItemComment:
        """Azure DevOps keeps no tags on a comment, so they are only handed back. Sent once and never retried: an answer that was lost may still
        have added it, and `list_comments` is how a second try finds that out."""
        if self._project_of.get(item_id.rpartition("-")[0]) not in self._s.comment_projects:
            raise TrackerReadOnlyError("the Azure DevOps tracker is read-only: this comment was not added to Azure DevOps")
        return self._post_comment(item_id, body, tags)

    def _post_comment(self, item_id: str, body: str, tags: list[str] | None) -> ItemComment:
        self._one(item_id)  # an item that is not there raises before anything is sent
        project, number = self._parse(item_id)
        try:
            response = self._http.request(
                "POST", f"{self._in(project)}/wit/workItems/{number}/comments", params={"api-version": COMMENTS_API_VERSION},
                json={"text": comment_html(body)},
            )
        except httpx.TransportError as exc:
            raise AzureDevOpsError(f"no answer from Azure DevOps ({type(exc).__name__}): check {item_id} for the comment before trying again") from None
        if response.status_code not in (200, 201):
            why = ": the token needs Work Items (read and write)" if response.status_code in (203, 401, 403) else ""
            raise AzureDevOpsError(f"Azure DevOps did not add the comment to {item_id} (HTTP {response.status_code}){why}")
        made = response.json()
        author = person_of(made.get("createdBy"))
        created = made.get("createdDate")
        return ItemComment(
            id=int(made.get("id") or made["commentId"]),
            item_id=item_id,
            author_id=author[0] if author else None,
            body=comment_text(made.get("text")) or body,
            tags=list(tags or []),
            created_at=(parse_ado_time(created) if created else datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(),
        )

    def create_item(self, payload: TrackerItem) -> TrackerItem:
        raise TrackerReadOnlyError("the Azure DevOps tracker is read-only: this item was not created in Azure DevOps")

    # ---- a move a person asked for, in the projects the operator named

    def change_prefixes(self) -> tuple[str, ...]:
        return tuple(sorted(prefix for prefix, project in self._project_of.items() if project in self._s.change_projects))

    def _may_change(self, item_id: str) -> None:
        if self._project_of.get(item_id.rpartition("-")[0]) not in self._s.change_projects:
            raise TrackerReadOnlyError("the Azure DevOps tracker is read-only: this item was not moved in Azure DevOps")

    def _forget(self, item_id: str) -> None:
        """What was read before a change is not what is there now."""
        self._single.pop(item_id, None)
        self._moves.pop(item_id, None)
        self._loaded_at = None

    @_reads_azure_devops
    def current_status(self, item_id: str) -> StatusMove:
        self._forget(item_id)  # a move is decided on the status as it is this moment
        item = self._one(item_id)
        return StatusMove(item.status_label or item.status, item.status)

    @_reads_azure_devops
    def status_moves(self, item_id: str) -> list[StatusMove]:
        """The states of the item's type. Azure DevOps may still refuse one its workflow does not reach from where the item is."""
        self._may_change(item_id)
        project, _ = self._parse(item_id)
        mapping = self._maps[project]
        fields = self._raw(item_id)["fields"]
        current = str(fields.get(mapping.field_of("status")) or "").lower()
        kind = quote(str(fields["System.WorkItemType"]), safe="")
        states = self._get(f"{self._in(project)}/wit/workitemtypes/{kind}/states")["value"]
        return [
            StatusMove(str(s["name"]), mapping.statuses.apply(str(s["name"])))
            for s in states
            if str(s.get("category") or "") != "Removed" and str(s["name"]).lower() != current
        ]

    @_reads_azure_devops
    def transition(self, item_id: str, to_status: str) -> TrackerItem:
        """Sent once and never retried: `current_status` is how a second try finds that it was made."""
        self._may_change(item_id)
        project, number = self._parse(item_id)
        change = [{"op": "add", "path": f"/fields/{self._maps[project].field_of('status')}", "value": to_status}]
        try:
            response = self._http.request(
                "PATCH", f"{self._in(project)}/wit/workitems/{number}", params={"api-version": API_VERSION},
                content=json.dumps(change), headers={"Content-Type": "application/json-patch+json"},
            )
        except httpx.TransportError as exc:
            raise AzureDevOpsError(f"no answer from Azure DevOps ({type(exc).__name__}): check {item_id} before trying again") from None
        finally:
            self._forget(item_id)
        if response.status_code != 200:
            why = {400: ": its workflow does not allow that move from where it is", 203: ": the token needs Work Items (read and write)",
                   401: ": the token needs Work Items (read and write)", 403: ": the token needs Work Items (read and write)"}.get(response.status_code, "")
            raise AzureDevOpsError(f"Azure DevOps did not move {item_id} (HTTP {response.status_code}){why}")
        return self._one(item_id)

    @_reads_azure_devops
    def add_change_note(self, item_id: str, body: str) -> None:
        self._may_change(item_id)
        self._post_comment(item_id, body, None)

    @_reads_azure_devops
    def is_project_member(self, item_id: str, *, email: str | None, name: str | None) -> bool:
        """The members of the project's teams, or, when the token may not read teams, the people who own its items."""
        project, _ = self._parse(item_id)
        try:
            people = self._team_members(project)
        except (_Forbidden, _NotFound):
            self._load()
            people = dict(self._owners)
        address, full_name = (email or "").strip().lower(), (name or "").strip().lower()
        if address and any(person.strip().lower() == address for person in people):
            return True
        return bool(full_name) and sum(shown.strip().lower() == full_name for shown in people.values()) == 1
