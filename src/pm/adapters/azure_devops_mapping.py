"""What P2 needs to know to read Azure DevOps projects: one mapping file per project (config/azure_devops/<project>.yaml) and the settings from .env.

Each file says, for its own project, which Azure DevOps states are which of P2's five statuses, which work item types are items, the prefix of the project's item ids,
which iterations mean "no sprint", and where each of the PRD's 15 attributes comes from (Appendix B). The format is written down in docs/azure_devops_mapping.md. The
settings carry the address, the project names and the token. Neither is ever written to.

Only the read-only token is used: AZURE_DEVOPS_PAT. AZURE_DEVOPS_LOADER_PAT, the token the demo data loader writes with, is never read here.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from pm.adapters.status_map import StatusMap
from pm.adapters.tracker import NO_SPRINT

DEFAULT_MAPPING_DIR = Path(__file__).resolve().parents[3] / "config" / "azure_devops"

# The PRD's 15 attributes (Appendix B). Project Name is the 16th row of that table; it comes from the per-project profile (LR-11), so it is not in the file.
ATTRIBUTES = (
    "epic_name",
    "task_id",
    "task_description",
    "assigned_to",
    "status",
    "parent",
    "sprint_no",
    "estimated_effort",
    "actual_effort",
    "effort_to_complete",
    "feature_name",
    "effort_at_completion",
    "variance",
    "capacity",
    "variance_reason",
)
FIELD, ITEM_MODEL, CALCULATED, NO_SOURCE = "field", "item-model", "calculated", "no-source"
KINDS = (FIELD, ITEM_MODEL, CALCULATED, NO_SOURCE)
# The three attributes that are an amount of effort. Each says its unit (G-46: every effort figure is labelled with its unit, project by project), because a project may
# count effort in hours or in story points and the two must never be added or compared.
EFFORT_ATTRIBUTES = ("estimated_effort", "actual_effort", "effort_to_complete")
UNITS = ("hours", "points")
PREFIX_SHAPE = re.compile(r"[A-Z][A-Z0-9_]{1,9}")  # the same shape Jira gives a project key
DEFAULT_SPRINT_DEPTH = 10
MAX_SPRINT_DEPTH = 20
TOP_LEVEL_KEYS = ("project", "id_prefix", "work_types", "statuses", "sprints", "attributes")


class AzureDevOpsError(Exception):
    """An Azure DevOps setting or call failed. The message says why and carries no token."""


class AzureDevOpsStatusMap(StatusMap):
    """Azure DevOps state name -> one of P2's five statuses (pm.adapters.status_map). A bad table raises AzureDevOpsError."""

    error = AzureDevOpsError


def file_name_of(project: str) -> str:
    """The name of a project's mapping file: its name in lower case, every run of other characters as one dash (Field Service Portal -> field-service-portal.yaml)."""
    return re.sub(r"[^a-z0-9]+", "-", project.lower()).strip("-") + ".yaml"


@dataclass(frozen=True)
class Attribute:
    kind: str
    reference_name: str | None = None  # the Azure DevOps field this is read from (System.State), for kind "field"
    unit: str | None = None  # hours or points: set for an effort attribute that is read from a field, and only then


@dataclass(frozen=True)
class SprintRules:
    no_sprint: tuple[str, ...]  # iteration paths that mean "in no sprint"
    depth: int = DEFAULT_SPRINT_DEPTH  # how many levels of the iteration tree are read


@dataclass(frozen=True)
class AzureDevOpsMapping:
    """The mapping file of one project."""

    project: str
    id_prefix: str
    work_types: tuple[str, ...]
    statuses: AzureDevOpsStatusMap = field(repr=False)
    sprints: SprintRules
    attributes: dict[str, Attribute]

    def field_of(self, attribute: str) -> str:
        """The Azure DevOps field an attribute is read from."""
        found = self.attributes[attribute]
        if found.reference_name is None:
            raise AzureDevOpsError(f"the mapping of {self.project} reads {attribute} from no field (it is {found.kind})")
        return found.reference_name

    def sprint_of(self, iteration_path: str | None) -> str:
        """The sprint an item sits in, by the iteration path it carries: the path itself, or "none" when it has none or the file lists it under `sprints: no_sprint`."""
        path = (iteration_path or "").strip()
        return NO_SPRINT if not path or path in self.sprints.no_sprint else path

    @classmethod
    def from_file(cls, path: str | Path) -> AzureDevOpsMapping:
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except yaml.YAMLError:
            raise AzureDevOpsError(f"{path}: this is not valid YAML") from None
        if not isinstance(data, dict):
            raise AzureDevOpsError(f"{path}: expected a table of settings")
        unknown = [str(k) for k in data if k not in TOP_LEVEL_KEYS]
        if unknown:
            raise AzureDevOpsError(f"{path}: not a setting of a mapping file: {', '.join(unknown)} (they are {', '.join(TOP_LEVEL_KEYS)})")
        project = _project(data.get("project"), path)
        return cls(
            project=project,
            id_prefix=_id_prefix(data.get("id_prefix"), path),
            work_types=_work_types(data.get("work_types"), path),
            statuses=AzureDevOpsStatusMap.from_table(data.get("statuses"), str(path)),
            sprints=_sprints(data.get("sprints"), project, path),
            attributes=_attributes(data.get("attributes"), path),
        )

    @classmethod
    def for_project(cls, project: str, directory: str | Path = DEFAULT_MAPPING_DIR) -> AzureDevOpsMapping:
        """The mapping file of this project, found by the project's name in the folder. Refused when there is none, or when it is another project's."""
        path = Path(directory) / file_name_of(project)
        if not path.is_file():
            raise AzureDevOpsError(f"there is no mapping file for {project!r}: expected {path}")
        found = cls.from_file(path)
        if found.project != project:
            raise AzureDevOpsError(f"{path} is the mapping of {found.project!r}, not of {project!r}")
        return found


def _project(value: Any, path: str | Path) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AzureDevOpsError(f"{path}: 'project:' must name the Azure DevOps project this file is for, like Field Service Portal")
    return value.strip()


def _id_prefix(value: Any, path: str | Path) -> str:
    if not isinstance(value, str) or not PREFIX_SHAPE.fullmatch(value):
        raise AzureDevOpsError(f"{path}: 'id_prefix:' must be capital letters and digits, 2 to 10 characters, starting with a letter, like FSP (got {value!r})")
    return value


def _work_types(value: Any, path: str | Path) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or not all(isinstance(t, str) and t.strip() for t in value):
        raise AzureDevOpsError(f"{path}: 'work_types:' must list at least one work item type, like Task")
    return tuple(t.strip() for t in value)


def _sprints(value: Any, project: str, path: str | Path) -> SprintRules:
    if value is None:
        value = {}
    if not isinstance(value, dict) or [k for k in value if k not in ("no_sprint", "depth")]:
        raise AzureDevOpsError(f"{path}: 'sprints:' may only set no_sprint (iteration paths that mean no sprint) and depth (how many levels to read)")
    no_sprint = value.get("no_sprint", [project])
    if not isinstance(no_sprint, list) or not all(isinstance(p, str) and p.strip() for p in no_sprint):
        raise AzureDevOpsError(f"{path}: 'sprints: no_sprint:' must list iteration paths, like {project}")
    depth = value.get("depth", DEFAULT_SPRINT_DEPTH)
    if isinstance(depth, bool) or not isinstance(depth, int) or not 1 <= depth <= MAX_SPRINT_DEPTH:
        raise AzureDevOpsError(f"{path}: 'sprints: depth:' must be a whole number from 1 to {MAX_SPRINT_DEPTH} (got {depth!r})")
    return SprintRules(no_sprint=tuple(p.strip() for p in no_sprint), depth=depth)


def _attributes(value: Any, path: str | Path) -> dict[str, Attribute]:
    if not isinstance(value, dict):
        raise AzureDevOpsError(f"{path}: 'attributes:' must list the 15 attributes of the PRD")
    missing, unknown = [a for a in ATTRIBUTES if a not in value], [a for a in value if a not in ATTRIBUTES]
    if missing or unknown:
        raise AzureDevOpsError(f"{path}: attributes missing: {', '.join(missing) or 'none'}; not among the 15: {', '.join(map(str, unknown)) or 'none'}")
    found: dict[str, Attribute] = {}
    for name in ATTRIBUTES:
        entry = value[name] if isinstance(value[name], dict) else {}
        kind, source = entry.get("kind"), entry.get("field")
        if kind not in KINDS:
            raise AzureDevOpsError(f"{path}: attribute {name} needs a kind, one of {', '.join(KINDS)}")
        if (kind == FIELD) != bool(source):
            raise AzureDevOpsError(f"{path}: attribute {name} is {kind}, so it {'needs' if kind == FIELD else 'must not name'} a field")
        found[name] = Attribute(kind=kind, reference_name=str(source) if source else None, unit=_unit(name, kind, entry.get("unit"), path))
    return found


def _unit(name: str, kind: str, unit: Any, path: str | Path) -> str | None:
    """An effort attribute read from a field must say its unit; nothing else may. A missing unit is refused, never assumed to be hours."""
    if name in EFFORT_ATTRIBUTES and kind == FIELD:
        if unit not in UNITS:
            raise AzureDevOpsError(f"{path}: attribute {name} is an amount of effort, so it needs a unit: {' or '.join(UNITS)} (got {unit!r})")
        return str(unit)
    if unit is not None:
        reason = "is not an amount of effort" if name not in EFFORT_ATTRIBUTES else f"is {kind}, not read from a field"
        raise AzureDevOpsError(f"{path}: attribute {name} {reason}, so it must not have a unit")
    return None


@dataclass(frozen=True)
class AzureDevOpsTrackerSettings:
    organization_url: str
    token: str = field(repr=False)
    projects: tuple[str, ...]
    mappings: dict[str, AzureDevOpsMapping] = field(repr=False)  # project name -> its mapping file
    timezone: str = "Asia/Colombo"
    cache_seconds: int = 60
    max_items: int = 20000
    comment_projects: tuple[str, ...] = ()  # the only projects a comment may be added in (PM_AZURE_DEVOPS_COMMENT_PROJECTS); none: only read
    change_projects: tuple[str, ...] = ()  # the only projects an item may be moved in when a person asks (PM_CHAT_CHANGE_PROJECTS)

    def __post_init__(self) -> None:
        unmapped = [p for p in self.projects if p not in self.mappings]
        if unmapped:
            raise AzureDevOpsError(f"there is no mapping for {', '.join(unmapped)}")
        prefixes = [self.mappings[p].id_prefix for p in self.projects]
        if len(set(prefixes)) != len(prefixes):
            raise AzureDevOpsError("two projects share an id prefix, so an item id would name two items")

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> AzureDevOpsTrackerSettings:
        env = os.environ if env is None else env
        missing = [n for n in ("AZURE_DEVOPS_ORG_URL", "AZURE_DEVOPS_PAT", "AZURE_DEVOPS_PROJECT") if not env.get(n, "").strip()]
        if missing:
            raise AzureDevOpsError(f"the Azure DevOps tracker needs {', '.join(missing)} in .env (AZURE_DEVOPS_PROJECT is a comma-separated list of project names)")
        projects = tuple(p.strip() for p in env["AZURE_DEVOPS_PROJECT"].split(",") if p.strip())
        comment_projects = tuple(p.strip() for p in env.get("PM_AZURE_DEVOPS_COMMENT_PROJECTS", "").split(",") if p.strip())
        if "*" in comment_projects:
            raise AzureDevOpsError("PM_AZURE_DEVOPS_COMMENT_PROJECTS takes project names, not *: name each project that may be written to")
        directory = env.get("PM_AZURE_DEVOPS_MAPPING_DIR") or DEFAULT_MAPPING_DIR
        return cls(
            organization_url=env["AZURE_DEVOPS_ORG_URL"].strip().rstrip("/"),
            token=env["AZURE_DEVOPS_PAT"].strip(),
            projects=projects,
            mappings={p: AzureDevOpsMapping.for_project(p, directory) for p in projects},
            timezone=env.get("PM_AZURE_DEVOPS_TIMEZONE", "Asia/Colombo").strip() or "Asia/Colombo",
            comment_projects=comment_projects,
            change_projects=tuple(p.strip() for p in env.get("PM_CHAT_CHANGE_PROJECTS", "").split(",") if p.strip() in projects),
        )
