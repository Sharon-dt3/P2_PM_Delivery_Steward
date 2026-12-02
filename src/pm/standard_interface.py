"""What DEB, the delivery console, expects of every agent: a mode switch and a heartbeat.

Neither changes what P2 does. `--mode` names the setting P2 already has (TEAMS_PUBLISHER_MODE) in the
words DEB uses for every agent, and the heartbeat is a small file P2 touches while the scheduler is
working, so a console can tell a working agent from a stopped one.
"""

from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

PUBLISHER_VARIABLE = "TEAMS_PUBLISHER_MODE"
MODES: dict[str, str] = {"log-only": "mock", "live": "power_automate"}
"""DEB's two modes, and the publisher each one selects. Nothing reaches Teams unless it is `live`."""

HEARTBEAT_VARIABLE = "PM_HEARTBEAT_PATH"
HEARTBEAT_SECONDS = 30
"""How often the running scheduler touches the heartbeat. DEB allows several times this much silence."""

FLOW_VARIABLE = "POWER_AUTOMATE_FLOW_URL"

_DEFAULT_HEARTBEAT = Path(__file__).resolve().parents[2] / "data" / "heartbeat" / "scheduler.beat"


def apply_mode(mode: str | None) -> None:
    """Select the publisher for this process. With no mode, the environment is left as it is."""
    if mode is not None:
        os.environ[PUBLISHER_VARIABLE] = MODES[mode]


def live_mode_problem(mode: str | None) -> str | None:
    """Why `--mode live` cannot work here, or None. Live posts through the Power Automate flow, so without its
    address nothing would reach Teams and every proposal would wait unseen: better to refuse to start."""
    if mode == "live" and not os.environ.get(FLOW_VARIABLE, "").strip():
        return f"--mode live needs {FLOW_VARIABLE} (set it in .env), so nothing was started."
    return None


def scheduler_is_working(scheduler: object) -> bool:
    """True while the scheduler is running and, where it can be seen, its thread is alive. The heartbeat is
    written only then: it vouches for the scheduler, not just for a program that is still waiting."""
    if not getattr(scheduler, "running", False):
        return False
    thread = getattr(scheduler, "_thread", None)
    return thread is None or thread.is_alive()


class Heartbeat:
    """A file holding the time of the last beat. Its absence means the agent is not running."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def default(cls) -> Heartbeat:
        return cls(Path(os.environ.get(HEARTBEAT_VARIABLE) or _DEFAULT_HEARTBEAT))

    def beat(self) -> None:
        """Write the current time, replacing the last beat in one step so a reader never sees half.
        A beat that cannot be written is logged and skipped: the heartbeat watches the scheduler, so it
        must never be able to stop it. The console then reports the scheduler unhealthy, which is true."""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).isoformat()
            with tempfile.NamedTemporaryFile(
                "w", dir=self.path.parent, delete=False, encoding="utf-8"
            ) as handle:
                handle.write(stamp + "\n")
            Path(handle.name).replace(self.path)
        except OSError as error:
            logger.warning("heartbeat_not_written path=%s error=%s: %s", self.path, type(error).__name__, error)

    def remove(self) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError as error:
            logger.warning("heartbeat_not_removed path=%s error=%s: %s", self.path, type(error).__name__, error)
