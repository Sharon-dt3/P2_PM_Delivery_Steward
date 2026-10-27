"""No part of P2 carries its own pattern for an item id.

The id format belongs to the tracker (RSA-91 for Jira, PM-031 for the seeded one) and is decided in one place, pm.item_keys. A pattern for `PM-123` written
anywhere else works for the seeded tracker only, and quietly ignores every Jira item: that is how commits, promises and risk-log entries came to miss them.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "pm"

# Places where a PM- id is deliberately the seeded tracker's own: the seed and its checks, the scripted stand-ins for the model, and the code that numbers a new
# item in the seeded tracker (Jira numbers its own items).
ALLOWED = (
    "seed/", "eval/", "scripted_summary.py", "scripted_weekly.py", "risk/scripted.py", "approval/tracker_apply.py",
)
MARKERS = ("PM-\\d", "PM-(\\d", "(?:PM|", "PM|RISK", "^PM-")


def _docstring_nodes(tree: ast.AST) -> set[int]:
    nodes = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant) and isinstance(first.value.value, str):
                nodes.add(id(first.value))
    return nodes


def test_no_pattern_for_a_pm_item_id_is_written_outside_the_item_key_module():
    found = []
    for path in sorted(SRC.rglob("*.py")):
        relative = path.relative_to(SRC).as_posix()
        if relative == "item_keys.py" or relative.startswith(ALLOWED[:2]) or relative in ALLOWED[2:]:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        docs = _docstring_nodes(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs:
                if any(marker in node.value for marker in MARKERS):
                    found.append(f"{relative}:{node.lineno}: {node.value[:70]!r}")

    assert not found, "an item id is matched by a pattern of its own, so Jira items are missed; use pm.item_keys:\n" + "\n".join(found)


def test_the_guard_does_catch_a_hard_coded_pattern(tmp_path):
    source = tmp_path / "x.py"
    source.write_text('import re\nITEM = re.compile(r"\\bPM-\\d+\\b")\n')
    tree = ast.parse(source.read_text())

    hits = [n for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str) and any(m in n.value for m in MARKERS)]

    assert hits
