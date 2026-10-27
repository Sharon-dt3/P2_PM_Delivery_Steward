"""Item ids as links, for a tracker that has pages to link to.

P2 names a tracker item by its id in every post (`RSA-12 moved from in_progress to in_review`). When the tracker is Jira, `link_items` writes each such id as a
link to its Jira page (`[RSA-12](https://yourcompany.atlassian.net/browse/RSA-12)`), so the reader can open the item. It is applied to the finished text, after
P2's grounding checks, so what is checked is exactly what P2 wrote; the link only changes how the id is displayed.

Only an id whose project is one the tracker reads is linked, so ordinary text such as UTF-8 or COVID-19 is left alone. Text that is already a markdown link is left
exactly as it is. A tracker with no pages (the mock) gets its text back unchanged.
"""

from __future__ import annotations

import re
from functools import lru_cache

from pm.adapters.tracker import Tracker
from pm.item_keys import ItemKeys, item_keys_of


@lru_cache(maxsize=8)
def _link_pattern(projects: tuple[str, ...]) -> re.Pattern[str]:
    """An existing markdown link (left as it is), or an id of one of these projects that is not part of a longer word, path or dashed run."""
    return re.compile(rf"\[[^\]]*\]\([^)]*\)|(?<![\w/\[-])({ItemKeys(projects).project_part()})-(\d+)(?![\w/\]-])")


def link_items(text: str, tracker: Tracker) -> str:
    """`text` with each item id of the tracker's projects written as a link. Unchanged for a tracker that has no item pages, or whose projects are not known."""
    url_for = getattr(tracker, "item_url", None)
    projects = item_keys_of(tracker).projects
    if url_for is None or not projects:
        return text

    def link(match: re.Match[str]) -> str:
        if match.group(1) is None:  # an existing link
            return match.group(0)
        key = f"{match.group(1)}-{match.group(2)}"
        return f"[{key}]({url_for(key)})"

    return _link_pattern(tuple(sorted(projects))).sub(link, text)
