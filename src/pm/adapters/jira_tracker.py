"""Jira Cloud as the delivery tracker (PM-04's interface, a real implementation). READ-ONLY.

Same narrow interface as TrackerMock (pm.adapters.tracker.Tracker): items, one item, comments, transition history, sprints and the roster. Nothing past it
knows Jira. It reads with GET requests to Jira Cloud's REST API v3 and its Agile API. The one thing it can write is a comment, and only in a project
named in PM_JIRA_COMMENT_PROJECTS; with none named it writes nothing. It never creates, edits or moves anything:
create_item(), add_comment() and transition() raise TrackerReadOnlyError, so an approved proposal that would write to the tracker is refused with that reason
and nothing in Jira changes. Writing is a deliberate later step.

STATUS: written against Jira Cloud's documented shapes and tested against a simulated Jira. scripts/check_jira_tracker.py is the read-only check to run
against the real one first. The assumptions that could be wrong:

  1. `GET /rest/api/3/search/jql` (nextPageToken, `expand=changelog`) lists issues with their change history.
  2. `GET /rest/api/3/field` names the Sprint field (schema custom `com.pyxis.greenhopper.jira:gh-sprint`), whose value on an issue is a list of
     {id, name, state, startDate, endDate}. A Jira without Jira Software has none, and every item then belongs to the sprint "none".
  3. `GET /rest/agile/1.0/board?projectKeyOrId=` and `GET /rest/agile/1.0/board/{id}/sprint` list the sprints; a board that cannot have sprints answers 400.
  4. `GET /rest/api/3/user/assignable/multiProjectSearch` lists the people issues in these projects can be assigned to.

STATUSES (PM-31). P2 knows five: backlog, in_progress, blocked, in_review, done. A Jira status is mapped to one of them ONLY by the explicit table in
config/jira_status_map.yaml. A status the table does not list is passed on exactly as Jira spells it, and the snapshot then shows it as UNMAPPED with that raw
value. It is never filed under the nearest status, and Jira's own status categories (To Do, In Progress, Done) are not used to guess. The same table is applied to
the history, so an item rebuilt "as it stood this morning" uses the same words as today's.

What it cannot say, and says so:
  * Items belong to the sprint Jira lists them in now; a carried-over item takes its active sprint, else the latest. An item in none is in the sprint "none".
  * A sprint with no start and end date is not listed (P2's Sprint needs both).
  * `blocked_since` is the day of the latest move into a status the table maps to blocked, in the project's timezone; None for anything not blocked now.
"""

from __future__ import annotations

import os
import time as _time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from pm.adapters.read_http import send_with_retries
from pm.adapters.status_map import StatusMap as _StatusMap
from pm.adapters.tracker import (
    NO_SPRINT,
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

__all__ = ["NO_SPRINT", "TrackerReadOnlyError"]  # still importable from here, where they were first written

DEFAULT_STATUS_MAP_PATH = Path(__file__).resolve().parents[3] / "config" / "jira_status_map.yaml"
PAGE = 100
SPRINT_SCHEMA = "com.pyxis.greenhopper.jira:gh-sprint"


class JiraError(Exception):
    """A Jira call failed. The message says why and carries no address, token or query value."""


class _NotFound(JiraError):
    """Jira answered 404. Callers that expect it turn it into ItemNotFoundError; anywhere else it is reported as a Jira error."""

    def __init__(self, path: str) -> None:
        super().__init__(f"Jira did not find {path} (HTTP 404)")


class _BadRequest(JiraError):
    def __init__(self, path: str, status: int) -> None:
        super().__init__(f"Jira answered HTTP {status} on GET {path}")
        self.status = status


# ---- statuses


class StatusMap(_StatusMap):
    """Jira status name -> one of P2's five statuses, from an explicit table (pm.adapters.status_map). A bad table raises JiraError."""

    error = JiraError


# ---- settings


@dataclass(frozen=True)
class JiraTrackerSettings:
    base_url: str
    email: str
    token: str = field(repr=False)
    projects: tuple[str, ...]
    status_map: StatusMap = field(repr=False)
    timezone: str = "Asia/Colombo"
    cache_seconds: int = 60
    max_issues: int = 20000
    comment_projects: tuple[str, ...] = ()  # the only projects a comment may be added in (PM_JIRA_COMMENT_PROJECTS); none: Jira is only read
    change_projects: tuple[str, ...] = ()  # the only projects an item may be moved in when a person asks (PM_CHAT_CHANGE_PROJECTS)

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> JiraTrackerSettings:
        env = os.environ if env is None else env
        missing = [n for n in ("JIRA_BASE_URL", "JIRA_EMAIL", "JIRA_API_TOKEN", "PM_JIRA_PROJECTS") if not env.get(n, "").strip()]
        if missing:
            raise JiraError(f"the Jira tracker needs {', '.join(missing)} in .env (PM_JIRA_PROJECTS is a comma-separated list of project keys, like RSA,BA)")
        projects = tuple(p.strip() for p in env["PM_JIRA_PROJECTS"].split(",") if p.strip())
        if "*" in projects and projects != ("*",):
            raise JiraError("PM_JIRA_PROJECTS: * (every project the account can see) cannot be combined with project keys")
        comment_projects = tuple(p.strip() for p in env.get("PM_JIRA_COMMENT_PROJECTS", "").split(",") if p.strip())
        if "*" in comment_projects:
            raise JiraError("PM_JIRA_COMMENT_PROJECTS takes project keys, not *: name each project that may be written to")
        return cls(
            base_url=env["JIRA_BASE_URL"].strip().rstrip("/"),
            email=env["JIRA_EMAIL"].strip(),
            token=env["JIRA_API_TOKEN"].strip(),
            projects=projects,
            comment_projects=comment_projects,
            change_projects=tuple(p.strip() for p in env.get("PM_CHAT_CHANGE_PROJECTS", "").split(",") if p.strip() and p.strip() != "*"),
            status_map=StatusMap.from_file(env.get("PM_JIRA_STATUS_MAP") or DEFAULT_STATUS_MAP_PATH),
            timezone=env.get("PM_JIRA_TIMEZONE", "Asia/Colombo").strip() or "Asia/Colombo",
        )


# ---- reading Jira


def parse_jira_time(text: str) -> datetime:
    """Jira writes 2026-10-22T13:45:00.000+0530; Python 3.10 wants the colon in the offset."""
    value = text.strip()
    if len(value) >= 5 and value[-5] in "+-" and value[-3] != ":":
        value = value[:-2] + ":" + value[-2:]
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _project_of(item_id: str) -> str:
    return item_id.rsplit("-", 1)[0]


def adf_document(text: str) -> dict[str, Any]:
    """Plain text as a Jira rich-text body, a paragraph for each line: what `adf_text` reads back."""
    paragraphs = [{"type": "paragraph", "content": [{"type": "text", "text": line}]} for line in text.splitlines() if line.strip()]
    return {"type": "doc", "version": 1, "content": paragraphs}


def adf_text(node: Any) -> str:
    """The plain text of a Jira rich-text (ADF) body. Anything it does not recognise contributes no text and no guess."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_text(n) for n in node)
    if isinstance(node, dict):
        if node.get("type") == "text":
            return str(node.get("text", ""))
        inner = adf_text(node.get("content"))
        return inner + ("\n" if node.get("type") in ("paragraph", "heading", "listItem") and inner else "")
    return ""


class JiraTracker(Tracker):
    writable = False

    def __init__(
        self,
        settings: JiraTrackerSettings,
        *,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = _time.sleep,
        clock: Callable[[], float] = _time.monotonic,
    ) -> None:
        self._s = settings
        self._zone = ZoneInfo(settings.timezone)
        self._http = httpx.Client(base_url=settings.base_url, auth=(settings.email, settings.token), timeout=30, transport=transport)
        self._sleep, self._clock = sleep, clock
        self._loaded_at: float | None = None
        self._items: dict[str, TrackerItem] = {}
        self._history: dict[str, list[TransitionRecord]] = {}
        self._raw_status: dict[str, str] = {}
        self._owner_names: dict[str, str] = {}  # account id -> the name Jira shows on the items that person owns, from the latest whole-project read
        self._sprint_field: str | None | bool = False  # False: not looked up yet
        self._sprints: tuple[float, list[Sprint]] | None = None
        self._people: tuple[float, list[Assignee]] | None = None
        self._keys: tuple[float, tuple[str, ...]] | None = None
        self._single: dict[str, tuple[float, TrackerItem, list[TransitionRecord]]] = {}

    # ---- the HTTP part

    def _get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        response = send_with_retries(
            self._http,
            "GET",
            path,
            params=params,
            sleep=self._sleep,
            unreachable=lambda exc: JiraError(f"could not reach Jira ({type(exc).__name__}) on GET {path}"),
        )
        if response.status_code == 401:
            raise JiraError("Jira rejected the credentials (HTTP 401). Check JIRA_EMAIL and JIRA_API_TOKEN, and that the token has not expired.")
        if response.status_code == 403:
            raise JiraError(f"Jira refused access (HTTP 403) on GET {path}. The account cannot see this.")
        if response.status_code == 404:
            raise _NotFound(path)
        if response.status_code >= 400:
            raise _BadRequest(path, response.status_code)
        return response.json()

    def _pages(self, path: str, key: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Every entry of a startAt/maxResults list (comments, sprints, people)."""
        out: list[dict[str, Any]] = []
        start = 0
        while True:
            data = self._get(path, {**(params or {}), "startAt": start, "maxResults": PAGE})
            page = data[key] if isinstance(data, dict) else data
            out.extend(page)
            if not page:
                return out
            if isinstance(data, dict):  # Jira may give fewer than asked for, so only its own "last page" or total says we are done
                if data.get("isLast") is True or ("total" in data and start + len(page) >= data["total"]):
                    return out
                if "isLast" not in data and "total" not in data and len(page) < PAGE:
                    return out
            start += len(page)

    def item_url(self, item_id: str) -> str:
        """The address of an item's page in Jira, for writing its id as a link in a post."""
        return f"{self._s.base_url}/browse/{item_id}"

    def project_keys(self) -> tuple[str, ...]:
        """The projects P2 reads. `PM_JIRA_PROJECTS=*` means every project the account can browse, looked up from Jira (so a new project is picked up without a change here)."""
        if self._s.projects != ("*",):
            return self._s.projects
        if self._keys and self._fresh(self._keys[0]):
            return self._keys[1]
        keys = tuple(sorted(str(p["key"]) for p in self._pages("/rest/api/3/project/search", "values")))
        if not keys:
            raise JiraError("this Jira account can browse no projects")
        self._keys = (self._clock(), keys)
        return keys

    def _fresh(self, loaded_at: float | None) -> bool:
        return loaded_at is not None and (self._clock() - loaded_at) < self._s.cache_seconds

    def _sprint_field_id(self) -> str | None:
        if self._sprint_field is False:
            # Stored only once Jira has answered: jobs share this reader, and one arriving meanwhile must not take the field to be missing.
            fields = self._get("/rest/api/3/field")
            self._sprint_field = next((f["id"] for f in fields if (f.get("schema") or {}).get("custom") == SPRINT_SCHEMA), None)
        return self._sprint_field  # type: ignore[return-value]

    # ---- turning Jira's shapes into P2's

    def _day(self, moment: datetime) -> str:
        return moment.astimezone(self._zone).date().isoformat()

    def _sprint_of(self, fields: dict[str, Any], sprint_field: str | None) -> str:
        sprints = (fields.get(sprint_field) if sprint_field else None) or []
        if not sprints:
            return NO_SPRINT
        for state in ("active", "future"):
            for sprint in sprints:
                if sprint.get("state") == state:
                    return str(sprint["id"])
        return str(max(sprints, key=lambda s: int(s["id"]))["id"])

    def _history_of(self, key: str, histories: list[dict[str, Any]]) -> list[TransitionRecord]:
        moves: list[TransitionRecord] = []
        for history in sorted(histories, key=lambda h: parse_jira_time(h["created"])):
            when = parse_jira_time(history["created"]).astimezone(timezone.utc).isoformat()
            for change in history.get("items", []):
                if change.get("field") == "status":
                    before, after = str(change.get("fromString") or ""), str(change.get("toString") or "")
                    moves.append(
                        TransitionRecord(
                            item_id=key, from_status=self._s.status_map.apply(before), to_status=self._s.status_map.apply(after), changed_at=when, from_label=before, to_label=after
                        )
                    )
        return moves

    def _build(self, raw: dict[str, Any], sprint_field: str | None) -> tuple[TrackerItem, list[TransitionRecord]]:
        key, fields = raw["key"], raw["fields"]
        changelog = raw.get("changelog") or {}
        histories = changelog.get("histories", [])
        if changelog.get("total", len(histories)) > len(histories):  # the search returns only part of a long history; the full one is read separately
            histories = self._pages(f"/rest/api/3/issue/{key}/changelog", "values")
        moves = self._history_of(key, histories)
        jira_status = str((fields.get("status") or {}).get("name") or "")
        status = self._s.status_map.apply(jira_status)
        created = parse_jira_time(fields["created"])
        blocked_since = None
        if status == "blocked":
            into_blocked = [m for m in moves if m.to_status == "blocked"]
            blocked_since = self._day(parse_jira_time(into_blocked[-1].changed_at)) if into_blocked else self._day(created)
        done_at = None
        if status == "done":
            into_done = [m for m in moves if m.to_status == "done"]
            done_at = self._day(parse_jira_time(into_done[-1].changed_at)) if into_done else self._day(created)  # an item that was never moved was created done
        assignee = fields.get("assignee")
        item = TrackerItem(
            id=key,
            title=str(fields.get("summary") or "").strip(),
            status=status,
            sprint_id=self._sprint_of(fields, sprint_field),
            assignee_id=assignee.get("accountId") if assignee else None,
            created_at=self._day(created),
            blocked_since=blocked_since,
            source_message_id=None,
            status_label=jira_status,
            done_at=done_at,
        )
        return item, moves

    def _load(self) -> None:
        if self._fresh(self._loaded_at):
            return
        sprint_field = self._sprint_field_id()
        fields = ["summary", "status", "assignee", "created", "project"] + ([sprint_field] if sprint_field else [])
        keys = self.project_keys()
        jql = f"project in ({', '.join(keys)}) ORDER BY created ASC"
        items: dict[str, TrackerItem] = {}
        history: dict[str, list[TransitionRecord]] = {}
        raw_status: dict[str, str] = {}
        owner_names: dict[str, str] = {}
        token = None
        while True:
            params: dict[str, Any] = {"jql": jql, "fields": ",".join(fields), "expand": "changelog", "maxResults": PAGE}
            if token:
                params["nextPageToken"] = token
            data = self._get("/rest/api/3/search/jql", params)
            for raw in data["issues"]:
                if len(items) >= self._s.max_issues:
                    raise JiraError(f"more than {self._s.max_issues} issues in {', '.join(keys)}; narrow PM_JIRA_PROJECTS")
                item, moves = self._build(raw, sprint_field)
                items[item.id], history[item.id] = item, moves
                raw_status[item.id] = str((raw["fields"].get("status") or {}).get("name") or "")
                owner = raw["fields"].get("assignee") or {}
                if owner.get("accountId") and str(owner.get("displayName") or "").strip():
                    owner_names[owner["accountId"]] = str(owner["displayName"]).strip()
            token = data.get("nextPageToken")
            if data.get("isLast", True) or not token:
                break
        self._items, self._history, self._raw_status, self._owner_names, self._loaded_at = items, history, raw_status, owner_names, self._clock()

    def _fetch_one(self, item_id: str) -> tuple[TrackerItem, list[TransitionRecord]]:
        """One item and its status history. Uses the whole-project read when that is fresh; otherwise asks Jira for this one issue only, so approving a single
        proposal never waits for every issue in every project to be read."""
        if self._fresh(self._loaded_at) and item_id in self._items:
            return self._items[item_id], self._history.get(item_id, [])
        cached = self._single.get(item_id)
        if cached and self._fresh(cached[0]):
            return cached[1], cached[2]
        sprint_field = self._sprint_field_id()
        wanted = ["summary", "status", "assignee", "created", "project"] + ([sprint_field] if sprint_field else [])
        try:
            raw = self._get(f"/rest/api/3/issue/{item_id}", {"expand": "changelog", "fields": ",".join(wanted)})
        except _NotFound:
            raise ItemNotFoundError(item_id) from None
        item, moves = self._build(raw, sprint_field)
        self._single[item_id] = (self._clock(), item, moves)
        return item, moves

    def _one(self, item_id: str) -> TrackerItem:
        return self._fetch_one(item_id)[0]

    # ---- the Tracker interface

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

    def get_item(self, item_id: str) -> TrackerItem:
        return self._one(item_id)

    def list_comments(self, item_id: str) -> list[ItemComment]:
        self._one(item_id)
        try:
            raw = self._pages(f"/rest/api/3/issue/{item_id}/comment", "comments", {"orderBy": "created"})
        except _NotFound:
            raise ItemNotFoundError(item_id) from None
        comments = [
            ItemComment(
                id=int(c["id"]),
                item_id=item_id,
                author_id=(c.get("author") or {}).get("accountId"),
                body=adf_text(c.get("body")).strip(),
                tags=[],
                created_at=parse_jira_time(c["created"]).astimezone(timezone.utc).isoformat(),
            )
            for c in raw
        ]
        return sorted(comments, key=lambda c: (c.created_at, c.id))

    def list_transitions(self, item_id: str) -> list[TransitionRecord]:
        return list(self._fetch_one(item_id)[1])

    def list_sprints(self) -> list[Sprint]:
        if self._sprints and self._fresh(self._sprints[0]):
            return list(self._sprints[1])
        found: dict[str, Sprint] = {}
        for project in self.project_keys():
            try:
                boards = self._pages("/rest/agile/1.0/board", "values", {"projectKeyOrId": project})
            except _NotFound:  # no Jira Software here: there are no sprints to list
                break
            for board in boards:
                try:
                    sprints = self._pages(f"/rest/agile/1.0/board/{board['id']}/sprint", "values", {"state": "active,closed,future"})
                except (_BadRequest, _NotFound):  # a board that cannot have sprints (a Kanban board)
                    continue
                for s in sprints:
                    if s.get("startDate") and s.get("endDate"):
                        found[str(s["id"])] = Sprint(id=str(s["id"]), display_name=str(s["name"]), start_date=self._day(parse_jira_time(s["startDate"])), end_date=self._day(parse_jira_time(s["endDate"])))
        result = sorted(found.values(), key=lambda s: (s.start_date, s.id))
        self._sprints = (self._clock(), result)
        return list(result)

    def list_assignees(self) -> list[Assignee]:
        """Everyone P2 may need to name: the people Jira lists as assignable in these projects, and every person who owns an item, by the name Jira shows on the item. The second
        group matters because someone can own an item without being assignable (a former colleague, or an account without that permission); without it P2 would show their raw
        account id. A person in both groups is named as the assignable list names them. An owner Jira gives no name for is not guessed at."""
        if self._people and self._fresh(self._people[0]):
            return list(self._people[1])
        self._load()
        people = self._pages("/rest/api/3/user/assignable/multiProjectSearch", "values", {"projectKeys": ",".join(self.project_keys())})
        named = dict(self._owner_names)
        named.update({p["accountId"]: str(p["displayName"]) for p in people if p.get("accountType", "atlassian") == "atlassian" and p.get("active", True)})
        result = sorted((Assignee(id=account, display_name=name) for account, name in named.items()), key=lambda a: a.id)
        self._people = (self._clock(), result)
        return list(result)

    def status_names_in_use(self) -> dict[str, int]:
        """How many items sit in each Jira status, by the name Jira gives it (before the mapping). For checking which statuses the mapping table covers."""
        self._load()
        counts: dict[str, int] = {}
        for name in self._raw_status.values():
            counts[name] = counts.get(name, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))

    # ---- writes: a comment, in the projects the operator named; nothing else

    def refusal(self, kind: str, item_id: str | None) -> str | None:
        allowed = self._s.comment_projects
        if not allowed:
            return None  # nothing may be written: each write says so itself
        if kind != "comment":
            return "only comments can be written to Jira: a new ticket is not created from here"
        project = _project_of(item_id or "")
        return None if project in allowed else f"comments are not allowed in Jira project {project}"

    def can_write(self, kind: str, item_id: str | None) -> bool:
        """Jira is only read, except for a comment in a project the operator named."""
        return bool(self._s.comment_projects) and self.refusal(kind, item_id) is None

    def add_comment(self, item_id: str, body: str, tags: list[str] | None = None) -> ItemComment:
        """Jira keeps no tags on a comment, so they are only handed back. Sent once and never retried: an answer that was lost may still have
        added it, and `list_comments` is how a second try finds that out."""
        if _project_of(item_id) not in self._s.comment_projects:
            raise TrackerReadOnlyError("the Jira tracker is read-only: this comment was not added to Jira")
        return self._post_comment(item_id, body, tags)

    def _post_comment(self, item_id: str, body: str, tags: list[str] | None) -> ItemComment:
        self._one(item_id)  # an item that is not there raises before anything is sent
        try:
            response = self._http.request("POST", f"/rest/api/3/issue/{item_id}/comment", json={"body": adf_document(body)})
        except httpx.TransportError as exc:
            raise JiraError(f"no answer from Jira ({type(exc).__name__}): check {item_id} for the comment before trying again") from None
        if response.status_code != 201:
            why = ": the account or its token may not add comments there" if response.status_code in (401, 403) else ""
            raise JiraError(f"Jira did not add the comment to {item_id} (HTTP {response.status_code}){why}")
        made = response.json()
        return ItemComment(
            id=int(made["id"]),
            item_id=item_id,
            author_id=(made.get("author") or {}).get("accountId"),
            body=body,
            tags=list(tags or []),
            created_at=parse_jira_time(made["created"]).astimezone(timezone.utc).isoformat(),
        )

    def create_item(self, payload: TrackerItem) -> TrackerItem:
        raise TrackerReadOnlyError("the Jira tracker is read-only: this item was not created in Jira")

    # ---- a move a person asked for, in the projects the operator named

    def change_prefixes(self) -> tuple[str, ...]:
        return self._s.change_projects

    def _may_change(self, item_id: str) -> None:
        if _project_of(item_id) not in self._s.change_projects:
            raise TrackerReadOnlyError("the Jira tracker is read-only: this item was not moved in Jira")

    def _forget(self, item_id: str) -> None:
        """What was read before a change is not what is there now."""
        self._single.pop(item_id, None)
        self._loaded_at = None

    def _transitions(self, item_id: str) -> list[dict[str, Any]]:
        try:
            return self._get(f"/rest/api/3/issue/{item_id}/transitions")["transitions"]
        except _NotFound:
            raise ItemNotFoundError(item_id) from None

    def current_status(self, item_id: str) -> StatusMove:
        self._forget(item_id)  # a move is decided on the status as it is this moment
        return super().current_status(item_id)

    def status_moves(self, item_id: str) -> list[StatusMove]:
        self._may_change(item_id)
        names = dict.fromkeys(str(t["to"]["name"]) for t in self._transitions(item_id))
        return [StatusMove(name, self._s.status_map.apply(name)) for name in names]

    def transition(self, item_id: str, to_status: str) -> TrackerItem:
        """Sent once and never retried: `current_status` is how a second try finds that it was made."""
        self._may_change(item_id)
        wanted = to_status.strip().lower()
        found = next((t for t in self._transitions(item_id) if str(t["to"]["name"]).strip().lower() == wanted), None)
        if found is None:
            raise JiraError(f"Jira does not offer a move of {item_id} to {to_status} from where it is")
        try:
            response = self._http.request("POST", f"/rest/api/3/issue/{item_id}/transitions", json={"transition": {"id": found["id"]}})
        except httpx.TransportError as exc:
            raise JiraError(f"no answer from Jira ({type(exc).__name__}): check {item_id} before trying again") from None
        finally:
            self._forget(item_id)
        if response.status_code != 204:
            why = {400: ": this move asks for more than a status, so make it in Jira", 401: ": the token was refused",
                   403: ": the account or its token may not move tickets there"}.get(response.status_code, "")
            raise JiraError(f"Jira did not move {item_id} (HTTP {response.status_code}){why}")
        return self._one(item_id)

    def add_change_note(self, item_id: str, body: str) -> None:
        self._may_change(item_id)
        self._post_comment(item_id, body, None)

    def is_project_member(self, item_id: str, *, email: str | None, name: str | None) -> bool:
        """The people Jira lets a ticket of the project be given to. Jira may hide their addresses, so a search by a full address that
        finds exactly one person is that person."""
        project = _project_of(item_id)
        for wanted, field_name in ((email, "emailAddress"), (name, "displayName")):
            if not (wanted or "").strip():
                continue
            key = wanted.strip().lower()
            found = self._get("/rest/api/3/user/assignable/search", {"project": project, "query": wanted.strip(), "maxResults": PAGE})
            people = [p for p in found if p.get("accountType", "atlassian") == "atlassian" and p.get("active", True)]
            if any(str(p.get(field_name) or "").strip().lower() == key for p in people):
                return True
            if field_name == "emailAddress" and len(people) == 1 and not people[0].get("emailAddress"):
                return True
        return False
