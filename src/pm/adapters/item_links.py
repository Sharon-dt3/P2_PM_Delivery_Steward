"""Item ids as links, for a tracker that has pages to link to.

P2 names a tracker item by its id in every post (`RSA-12 moved from in_progress to in_review`). When the tracker is Jira, `link_items` writes each such id as a
link to its Jira page (`[RSA-12](https://yourcompany.atlassian.net/browse/RSA-12)`), so the reader can open the item. It is applied to the finished text, after
P2's grounding checks, so what is checked is exactly what P2 wrote; the link only changes how the id is displayed.

Only an id whose project is one the tracker reads is linked, so ordinary text such as UTF-8 or COVID-19 is left alone. Text that is already a markdown link is left
exactly as it is. A tracker with no pages (the mock) gets its text back unchanged.
"""

from __future__ import annotations

import re

from pm.adapters.tracker import Tracker

_ALREADY_A_LINK_OR_AN_ID = re.compile(r"\[[^\]]*\]\([^)]*\)|(?<![\w/\[-])([A-Z][A-Z0-9_]{1,9})-(\d+)\b(?![\w/\]-])")


def link_items(text: str, tracker: Tracker) -> str:
    """`text` with each item id of the tracker's projects written as a link. Unchanged for a tracker that has no item pages."""
    url_for = getattr(tracker, "item_url", None)
    project_keys = getattr(tracker, "project_keys", None)
    if url_for is None or project_keys is None:
        return text
    known = set(project_keys())

    def link(match: re.Match[str]) -> str:
        if match.group(1) is None or match.group(1) not in known:  # an existing link, or something that only looks like an id
            return match.group(0)
        key = f"{match.group(1)}-{match.group(2)}"
        return f"[{key}]({url_for(key)})"

    return _ALREADY_A_LINK_OR_AN_ID.sub(link, text)
