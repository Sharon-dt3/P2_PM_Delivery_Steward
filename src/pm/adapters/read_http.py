"""One request to a tracker's web API, retried the same way for every real tracker (Jira, Azure DevOps).

Only the things that are worth asking again are asked again: a connection that failed, and an answer of 429, 502, 503 or 504 (waiting as long as the tracker's own
Retry-After says, up to 30 seconds, and otherwise a little longer each time). What a tracker makes of the final answer (401, 403, 404, anything else) is its own
business, in its own words, so this module hands the response back.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx

RETRY_STATUSES = frozenset({429, 502, 503, 504})
MAX_TRIES = 3
MAX_WAIT_SECONDS = 30.0


def send_with_retries(
    http: httpx.Client,
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json: Any = None,
    sleep: Callable[[float], None],
    unreachable: Callable[[Exception], Exception],
) -> httpx.Response:
    """The tracker's answer to this request. `unreachable` turns a connection that kept failing into the tracker's own error (it must not carry an address or a token)."""
    for attempt in range(1, MAX_TRIES + 1):
        try:
            response = http.request(method, path, params=params, json=json)
        except httpx.TransportError as exc:
            if attempt == MAX_TRIES:
                raise unreachable(exc) from None
            sleep(attempt)
            continue
        if response.status_code in RETRY_STATUSES and attempt < MAX_TRIES:
            wait = response.headers.get("Retry-After", "")
            sleep(min(float(wait), MAX_WAIT_SECONDS) if wait.replace(".", "", 1).isdigit() else float(attempt))
            continue
        return response
    raise unreachable(RuntimeError("no attempt was made"))  # unreachable; keeps the type checker satisfied
