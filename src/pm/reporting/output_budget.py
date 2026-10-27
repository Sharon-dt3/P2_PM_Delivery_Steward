"""How many tokens the model may write for one section.

The default for a structured answer is 1024 tokens. A section that has many facts needs a line for each, and the answer is cut off partway through its
JSON when the limit is reached; the cut-off call comes back as `{}`, every retry meets the same limit, and the section is then shown as recorded. So the
limit grows with the facts the section has to cover, and is never below the default.
"""

from __future__ import annotations

DEFAULT_TOKENS = 1024
TOKENS_BASE = 300  # the answer's own wrapping
TOKENS_PER_FACT = 220  # one line: its text, a quote of the fact, its reference id and kind (measured at about 75 to 150)
TOKENS_MAX = 8192


def tokens_for(fact_count: int) -> int:
    """The output limit for a section that has `fact_count` facts to write about."""
    return min(TOKENS_MAX, max(DEFAULT_TOKENS, TOKENS_BASE + TOKENS_PER_FACT * fact_count))
