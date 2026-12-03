"""A tracker's status names -> one of P2's five statuses, from an explicit table. Shared by every real tracker (Jira, Azure DevOps).

A name the table does not list is passed on exactly as the tracker spells it, and P2 shows it as UNMAPPED with that raw value. It is never filed under the nearest
status. Matching ignores case and surrounding spaces and nothing else. A name may appear under one status only.

Each tracker subclasses this and sets `error` to its own exception, so a bad table is reported in that tracker's words.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from pm.seed.build import CANONICAL_STATUSES


class StatusMap:
    error: type[Exception] = ValueError  # what a bad table raises; a tracker's own subclass names its own error

    def __init__(self, table: dict[str, list[str]], where: str | None = None) -> None:
        """`where` names the file the table was read from, so a refusal says which file to fix; without it the message does not name one."""
        at = f"{where}: " if where else ""
        self._by_name: dict[str, str] = {}
        for canonical, names in table.items():
            if canonical not in CANONICAL_STATUSES:
                raise self.error(f"{at}the status map names {canonical!r}, which is not one of P2's statuses: {', '.join(sorted(CANONICAL_STATUSES))}")
            for name in names or []:
                key = str(name).strip().lower()
                if key in self._by_name and self._by_name[key] != canonical:
                    raise self.error(f"{at}the status map lists {name!r} under both {self._by_name[key]} and {canonical}")
                self._by_name[key] = canonical

    @classmethod
    def from_table(cls, data: object, where: str) -> StatusMap:
        """From the parsed `statuses:` table of a mapping file; `where` names the file in the message when it is not a table."""
        if not isinstance(data, dict):
            raise cls.error(f"{where}: expected a 'statuses:' table mapping each of P2's statuses to a list of the tracker's status names")
        return cls({str(k): list(v or []) for k, v in data.items()}, where)

    @classmethod
    def from_file(cls, path: str | Path) -> StatusMap:
        loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return cls.from_table(loaded.get("statuses"), str(path))

    def apply(self, status: str) -> str:
        """P2's status for this tracker status, or the status exactly as the tracker spells it when the table does not list it."""
        return self._by_name.get(status.strip().lower(), status)

    def is_mapped(self, status: str) -> bool:
        return status.strip().lower() in self._by_name
