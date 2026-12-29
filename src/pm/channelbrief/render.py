"""A channel brief as the message that is posted: fixed templates over the facts (pm.channelbrief.facts). No model, no rewording.

Every line is one of P1's grounded lines, shown exactly as P1 verified it with the message it came from, or a fact computed in code from
real rows (a promise's due date, an item this agent made from a message, who had no say). The same facts always make the same message.

A section with nothing in it says so ("none recorded") instead of vanishing: a quiet channel gets an honest quiet brief, not a padded one.
Long sections are cut at LINES_PER_SECTION and say how many more there are; nothing is dropped silently.
"""

from __future__ import annotations

import os
import re

from pm.approval.proposals import format_brief_message, format_summary_message
from pm.channelbrief.facts import MORNING, ChannelBriefFacts, Line

LINES_PER_SECTION = 5
COMMITS_PER_AUTHOR = 20  # a busy day has dozens; the same setting that changes the other limit changes this
ENV_LINES = "PM_CHANNEL_BRIEF_LINES"
TITLES = {"blockers": "Blockers", "decisions": "Decisions", "updates": "Updates", "questions": "Open questions"}
PROMISE_STATE = {
    "past_due": "past its due date; nothing here says it was done",
    "due_today": "due today",
    "upcoming": "coming up",
    "no_date": "no date given",
}


def _limit(default: int = LINES_PER_SECTION) -> int:
    raw = (os.environ.get(ENV_LINES) or "").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else default


def _who(line: Line) -> str:
    return f"{line.author}, " if line.author else ""


def _source(line: Line) -> str:
    """How a reader gets to the message: P1's own link to it when P1 has one (as in P1's daily digest), else the message id."""
    return f"[source]({line.url})" if line.url else f"message {line.message_id}"


def _by_message(lines) -> list[list[Line]]:
    """P1 may record one message as several lines (it splits a long message into the points it makes). They are one person saying one thing in
    one place, so they are shown as one bullet, in the order P1 recorded them, in the order the messages first appear."""
    groups: dict[str, list[Line]] = {}
    for line in lines:
        groups.setdefault(line.message_id, []).append(line)
    return list(groups.values())


def _line(group: list[Line]) -> str:
    """One bullet for one message: every line of it exactly as P1 recorded it, joined with a space, then who said it and where."""
    first = group[0]
    return f"- {' '.join(line.text for line in group)} ({_who(first)}{_source(first)})"


def _days(n: int) -> str:
    return "1 day" if n == 1 else f"{n} days"


def _plain(text: str) -> str:
    """Words from git, shown as they are but unable to make a disguised link: "[words](url)" becomes "[words] (url)"."""
    return re.sub(r"\]\s*\(", "] (", text)


def _commit_section(commits) -> list[str]:
    """The day's commits, each author's under their name, each with a link to it on GitHub."""
    by_author: dict[str, list] = {}
    for c in commits:
        by_author.setdefault(c.author, []).append(c)
    unnamed = sum(1 for c in commits if c.item_ref is None)
    limit = _limit(COMMITS_PER_AUTHOR)
    out = ["", f"## Commits on {commits[0].day} ({len(commits)}; {unnamed} name no item)"]
    for author, mine in sorted(by_author.items(), key=lambda pair: pair[0].casefold()):
        out.append(f"**{_plain(author)}** ({len(mine)})")
        for c in mine[:limit]:
            note = ""
            if c.item_ref is not None:
                note = f"; names {c.item_ref}" if c.item_known else f"; names {c.item_ref}, which is not in the tracker"
            source = f" ([source]({c.url}))" if c.url else ""
            where = f"{c.repo}{note}" if c.repo else note.removeprefix("; ")
            out.append(f"- {c.sha}: {_plain(c.subject)} ({where}){source}")
        if len(mine) > limit:
            out.append(f"- and {len(mine) - limit} more")
    return out


def render_content(facts: ChannelBriefFacts) -> str:
    """The body of the message (without its dated title)."""
    limit = _limit()
    out = [f"{facts.channel_name}: what the team said, from P1's record for {facts.record_date}."]
    if facts.kind == MORNING and facts.record_age_days > 1:
        out.append(f"This is the newest record on file, {_days(facts.record_age_days)} old: nothing newer has been recorded.")
    out.append("Every line below is quoted from that record or computed from it; none of it is generated.")
    if facts.commits:
        out.append("Commits are read from the project's git history, as written.")

    for name in ("blockers", "decisions", "updates", "questions"):
        lines = _by_message(facts.sections[name])
        out += ["", f"## {TITLES[name]} ({len(lines)})"]
        if not lines:
            out.append("- none recorded")
            continue
        out += [_line(line) for line in lines[:limit]]
        if len(lines) > limit:
            out.append(f"- and {len(lines) - limit} more in the record ({len(lines)} in all)")

    if facts.promises:
        out += ["", f"## Said they would ({len(facts.promises)})"]
        for p in facts.promises[:limit]:
            due = f"due {p.due_iso}" if p.due_iso else "no date given"
            out.append(f"- {_who(p.line)}\"{p.line.text}\" ({due}: {PROMISE_STATE[p.state]}; {_source(p.line)})")
        if len(facts.promises) > limit:
            out.append(f"- and {len(facts.promises) - limit} more")

    if facts.work:
        out += ["", f"## Turned into work ({len(facts.work)})"]
        for w in facts.work[:limit]:
            out.append(f"- {w.ref} ({w.label}): {w.title} (from message {w.message_id})")
        if len(facts.work) > limit:
            out.append(f"- and {len(facts.work) - limit} more")

    if facts.unassigned:
        out += ["", f"## Nobody owns these yet ({len(facts.unassigned)})"]
        for w in facts.unassigned[:limit]:
            out.append(f"- {w.ref} ({w.label}): {w.title} (from message {w.message_id})")
        if len(facts.unassigned) > limit:
            out.append(f"- and {len(facts.unassigned) - limit} more")

    if facts.commits:
        out += _commit_section(facts.commits)

    if facts.silent:
        out += ["", "## No say that day"]
        out += [f"- {who}: {what.lower()}" for who, what in facts.silent]
    return "\n".join(out)


def render_message(facts: ChannelBriefFacts, *, label: str = "") -> str:
    """The exact text posted: an optional label, the dated title, then the brief."""
    content = render_content(facts)
    return (format_brief_message if facts.kind == MORNING else format_summary_message)(label, facts.local_date, content)


def render_with_tracker(
    kind: str, tracker_name: str, local_date: str, *, tracker_content: str | None, tracker_missing: str = "", facts: ChannelBriefFacts | None = None,
    chat_missing: str = "", label: str = "", chat: bool = True, commits: tuple = (), closed: str = "",
) -> str:
    """A morning brief or end-of-day summary made with the tracker: the tracker's part first, then the chat's. A part that could not be made says so in one line instead of
    vanishing."""
    out = [f"**From {tracker_name}**", "", tracker_content if tracker_content is not None else f"Not available: {tracker_missing}."]
    if closed:
        out += ["", closed]
    if facts is not None:
        out += ["", "**From the team chat**", "", render_content(facts)]
    elif chat:
        out += ["", "**From the team chat**", "", f"Nothing to report: {chat_missing}."]
    if facts is None and commits:  # with a chat part, the commits are already in it
        out += _commit_section(commits)
    return (format_brief_message if kind == MORNING else format_summary_message)(label, local_date, "\n".join(out))


def render_quiet(kind: str, local_date: str, *, tracker_name: str = "", tracker_note: str = "", chat: bool = True, label: str = "") -> str:
    """The short note for a day with nothing to report, so that the day is not silently missed. `tracker_name` is "" for a brief made from the chat alone."""
    out = []
    if tracker_name:
        out += [f"**From {tracker_name}**", "", f"{tracker_note[:1].upper()}{tracker_note[1:]}."]
    if chat:
        out += ([""] if out else []) + ["**From the team chat**", "", "No work summary is available."]
    return (format_brief_message if kind == MORNING else format_summary_message)(label, local_date, "\n".join(out))


def evidence_lines(facts: ChannelBriefFacts) -> list[dict]:
    """Every line the message carries, with the message it rests on, in the shape a proposal keeps (what the agent proposed, untouched)."""
    lines = [{"section": line.section, "reference_id": line.message_id, "text": line.text, "quote": line.quote} for line in facts.lines()]
    lines += [{"section": "promise", "reference_id": p.line.message_id, "text": p.line.text, "quote": p.line.quote} for p in facts.promises]
    lines += [{"section": f"work:{w.kind}", "reference_id": w.message_id, "text": f"{w.ref}: {w.title}", "quote": None} for w in facts.work]
    lines += [{"section": "unassigned:tracker", "reference_id": w.message_id, "text": f"{w.ref}: {w.title}", "quote": None} for w in facts.unassigned]
    return lines + commit_evidence(facts.commits)


def commit_evidence(commits) -> list[dict]:
    return [{"section": "commit:unreferenced" if c.item_ref is None else "commit:referenced", "reference_id": c.sha, "text": f"{c.sha}: {c.subject}", "quote": None}
            for c in commits]
