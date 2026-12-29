"""What a tracker item id looks like, decided in one place.

Every part of P2 that has to find an item id in text (a commit message, a promise in chat, a line of a channel record), or to check that a value is one,
asks this module. None of them carries its own pattern, so a different id format is one change here and not eight elsewhere.

The ids come from the tracker itself. `item_keys_of(tracker)` reads the projects the tracker reports (`project_keys()`: RSA, CAG, VIZ ... for Jira, the
prefix of the seeded items for the mock) and matches exactly those, so a new or renamed project is picked up with no change, there is no limit on how long
a key is, and ordinary text such as UTF-8 or ISO-8601 is not mistaken for an item. When the tracker cannot say (it is unreachable and nothing was read yet,
or it has no list of projects), the general shape of a key is used instead: capital letters, digits and underscores, a dash, a number (RSA-91).

`PM_ITEM_KEY_PATTERN` replaces that general shape (the part before the dash) for a tracker whose keys are written differently. It does not change how an
id is matched when the tracker's own projects are known.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass

logger = logging.getLogger(__name__)

ENV_SHAPE = "PM_ITEM_KEY_PATTERN"
DEFAULT_SHAPE = r"[A-Z][A-Z0-9_]{1,9}"  # Jira's default rule for a project key: starts with a capital, 2 to 10 characters
PLAN_ROW_PREFIX = "PM"  # the seeded tracker's prefix; the plan's own row numbers (PM-29) share it
PLAN_ROW_MIN_DIGITS = 3  # the seeded items have three digits (PM-031); a plan row has two, and is not an item


def shape() -> str:
    """The pattern for the project part of a key when the tracker's projects are not known."""
    custom = (os.environ.get(ENV_SHAPE) or "").strip()
    if not custom:
        return f"(?:{DEFAULT_SHAPE})"
    try:
        re.compile(custom)
    except re.error as exc:
        raise ValueError(f"{ENV_SHAPE} is not a valid pattern ({exc}): {custom!r}") from None
    return f"(?:{custom})"


TYPED_DASHES = "-\u2010\u2011\u2013\u2212"  # a hyphen, the two Unicode hyphens, an en dash and a minus sign


@dataclass(frozen=True)
class ItemKeys:
    """The item ids of one tracker. `projects` is the list of its project keys, or None when only the general shape is known."""

    projects: tuple[str, ...] | None = None

    def project_part(self) -> str:
        """The pattern for the part of a key before the dash: the tracker's own projects, each matched as plain text (the dash that must follow settles RSA against RSAX)."""
        if not self.projects:
            return shape()
        return "(?:" + "|".join(re.escape(p) for p in sorted(set(self.projects))) + ")"

    def pattern(self) -> re.Pattern[str]:
        """A key in running text: not part of a longer word or of a longer dashed run, so `ABC-RSA-91` and `RSA-91-x` name no item."""
        return re.compile(rf"(?<![\w-])({self.project_part()})-(\d+)(?![\w-])")

    def find(self, text: str, *, plan_rows_are_not_items: bool = False) -> list[str]:
        """Each distinct item id the text names, in the order it first names them.

        `plan_rows_are_not_items` drops a short id of the seeded prefix (PM-29): that is a row of the plan, not an item. It only applies to that prefix."""
        found: list[str] = []
        for match in self.pattern().finditer(text or ""):
            project, number = match.group(1), match.group(2)
            if plan_rows_are_not_items and project == PLAN_ROW_PREFIX and len(number) < PLAN_ROW_MIN_DIGITS:
                continue
            key = f"{project}-{number}"
            if key not in found:
                found.append(key)
        return found

    def find_typed(self, text: str) -> list[str]:
        """`find`, for what a person typed in a message: any letter case, and the dashes a phone or an editor puts in place of a hyphen. Only when
        the tracker's projects are known, so that no other word with a number is taken for an item; otherwise exactly `find`."""
        if not self.projects:
            return self.find(text)
        spelled = {p.casefold(): p for p in self.projects}
        typed = re.compile(rf"(?<![\w-])({self.project_part()})[{TYPED_DASHES}](\d+)(?![\w-])", re.IGNORECASE)
        return list(dict.fromkeys(f"{spelled[m.group(1).casefold()]}-{m.group(2)}" for m in typed.finditer(text or "")))

    def first(self, text: str, *, plan_rows_are_not_items: bool = False) -> str | None:
        keys = self.find(text, plan_rows_are_not_items=plan_rows_are_not_items)
        return keys[0] if keys else None

    def is_key(self, value: str | None) -> bool:
        """Whether the whole value is exactly one item id."""
        return bool(value) and self.pattern().fullmatch(value) is not None


SHAPE_ONLY = ItemKeys()  # what the code falls back to when it has no tracker to ask

_last_good: tuple[str, ...] | None = None  # the last list of projects a tracker gave, kept for when it cannot be asked again


def item_keys_of(tracker) -> ItemKeys:
    """The item ids of `tracker`. A tracker that cannot list its projects, or lists none, gives the general shape; one that fails to answer gives the
    last list it did give, and the general shape when it never has."""
    global _last_good
    ask = getattr(tracker, "project_keys", None)
    if ask is None:
        return SHAPE_ONLY
    try:
        projects = tuple(ask())
    except Exception as exc:  # noqa: BLE001 - not knowing the projects must not stop a brief: fall back, and say so
        logger.warning("item_keys_projects_unavailable error=%s: %s", type(exc).__name__, exc)
        return ItemKeys(_last_good) if _last_good else SHAPE_ONLY
    if not projects:
        return SHAPE_ONLY
    _last_good = projects
    return ItemKeys(projects)


def reset_last_good() -> None:
    """For tests: forget the last list of projects."""
    global _last_good
    _last_good = None


def is_item_key_shape(value: str | None) -> bool:
    """Whether the value is written like an item id of any tracker, without asking one (for a stored value that is checked where no tracker is at hand)."""
    return SHAPE_ONLY.is_key(value)
