"""The tickets as they stood when a channel's end-of-day summary was made, kept so the next one can say what is different now.

Rebuilding that morning from the tracker's history cannot show a ticket that has since been removed or handed to someone else, takes one made
during the day for one that was already there, and misses whatever changed overnight. A copy of what was seen shows all of them. It is a file
beside the database, one for each channel and tracker, holding the last two days: a second run on one day compares with the day before."""

from __future__ import annotations

import hashlib
import json
import logging
import os
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from pm.state.snapshot import NormalizedItem

logger = logging.getLogger(__name__)

FOLDER = "evening_seen"
DAYS_KEPT = 2


@dataclass(frozen=True)
class Seen:
    at: str  # the moment the tickets were seen, ISO
    items: list[NormalizedItem]


class LastSeen:
    def __init__(self, db_path: str | Path, channel_id: str, tracker: str) -> None:
        name = hashlib.sha256(f"{tracker}|{channel_id}".encode()).hexdigest()[:16]
        self.path = Path(db_path).resolve().parent / FOLDER / f"{name}.json"

    def _days(self) -> dict:
        try:
            return dict(json.loads(self.path.read_text(encoding="utf-8"))["days"])
        except FileNotFoundError:
            return {}
        except (ValueError, KeyError, TypeError) as exc:  # a damaged copy costs one day's comparison, not the summary
            logger.warning("evening_seen_unreadable file=%s error=%s", self.path.name, type(exc).__name__)
            return {}

    def before(self, day: str) -> Seen | None:
        """What was seen on the latest day before `day` (YYYY-MM-DD); None when nothing earlier is kept."""
        days = self._days()
        earlier = sorted(d for d in days if d < day)
        if not earlier:
            return None
        kept = days[earlier[-1]]
        return Seen(kept["at"], [NormalizedItem(**item) for item in kept["items"]])

    def keep(self, day: str, at: str, items: Sequence[NormalizedItem]) -> None:
        """The first copy of a day is the one that counts."""
        days = self._days()
        if day in days:
            return
        days[day] = {"at": at, "items": [item.model_dump() for item in items]}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".part")
        part.write_text(json.dumps({"days": {d: days[d] for d in sorted(days)[-DAYS_KEPT:]}}), encoding="utf-8")
        os.replace(part, self.path)
