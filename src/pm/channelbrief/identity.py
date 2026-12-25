"""Who made a message and where it was posted, said on the message itself.

A post in a Teams channel should say which agent made it, for which project, and which channel it belongs to, so a reader never has to guess. The words
are added above and below the text; nothing in the text is changed. Only a P2 that DEB made says it: its settings carry `PM_AGENT_NAME`. The main agent
has none and posts exactly what it always did. A part that is not known is left out, never written as a blank.
"""

from __future__ import annotations

import os

from pm.scheduling.own_channels import own_channels

ENV_AGENT = "PM_AGENT_NAME"
ENV_PROJECT = "PM_PROJECT_NAME"


def identify(text: str, channel_id: str) -> str:
    """`text` with a line naming the agent, project and channel above it and a sentence saying the same below it."""
    agent = os.environ.get(ENV_AGENT, "").strip()
    if not agent:
        return text
    project = os.environ.get(ENV_PROJECT, "").strip()
    channel = own_channels().get(channel_id, "")
    facts = [("Agent", agent), ("Project", project), ("Channel", channel)]
    heading = " · ".join(f"{label}: {value}" for label, value in facts if value)
    made = f"Made by {agent}" + (f" for {project}" if project else "") + (f", posted to {channel}" if channel else "")
    return f"*{heading}*\n\n{text.rstrip(chr(10))}\n\n*{made}.*\n"
