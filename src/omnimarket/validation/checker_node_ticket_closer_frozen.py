# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refuse new features on the node ticket closer while the Temporal closer schedule is declared (OMN-27518).

RULING 2026-12-04T23:25:03Z: the Temporal closer replaces the node ticket closer, so work goes
into the Temporal closer, not the node closer. The schedule is "declared" when the worker unit
contract serves the ``sprint-closer`` entry (see ``omnimarket.validation.checker_sprint_closer_temporal_wired``
for the wiring guard itself). While it is, a diff against the base that adds a file, a function,
a class or a contract entry under the node closer package is refused; removals and edits of
existing lines pass.

Pre-commit uses --staged to inspect the proposed commit. CI and the default invocation
check the committed branch. Both compare against the merge base with --base (default origin/dev).
"""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
UNITS = "src/omnimarket/nodes/node_temporal_health_alarm_effect/contract.yaml"
NODE_CLOSER = "src/omnimarket/nodes/node_ticket_closer_scheduled_effect/"
_FEATURE = re.compile(
    r"^\+\s*(?:async\s+def |def |class |- name:|- topic:|topic:|subscribe_topics:|publish_topics:)"
)


def schedule_declared(text: str) -> bool:
    """True when the worker unit contract serves the Temporal sprint closer."""
    data: Any = yaml.safe_load(text)
    served = (data.get("worker") or {}).get("also_serves") or []
    return any(e.get("name") == "sprint-closer" for e in served)


def find_freeze_violations(diff: str, *, schedule_is_declared: bool) -> list[str]:
    """Return one line per feature the diff adds to the node closer."""
    if not schedule_is_declared:
        return []
    out: list[str] = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else ""
        elif line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1]
        elif current.startswith(NODE_CLOSER) and "/tests/" not in current:
            if line.startswith("--- /dev/null"):
                out.append(f"{current}: new file added to the node ticket closer")
            elif _FEATURE.match(line):
                out.append(
                    f"{current}: adds `{line[1:].strip()}` to the node ticket closer"
                )
    return out


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
    ).stdout


def main(argv: list[str] | None = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    base = "origin/dev"
    if args_in[:1] == ["--base"] and len(args_in) == 2:
        base = args_in[1]
    elif args_in and args_in != ["--staged"]:
        sys.stderr.write(
            "usage: checker_node_ticket_closer_frozen [--base REF | --staged]\n"
        )
        return 2
    if args_in == ["--staged"]:
        # Include the whole branch, even when this commit only touches one file.
        # The worker declaration must come from the same index as the diff.
        diff = _git("diff", "--cached", "--merge-base", base, "--", NODE_CLOSER)
        worker_ref = f":{UNITS}"
    else:
        diff = _git("diff", f"{base}...HEAD", "--", NODE_CLOSER)
        worker_ref = f"HEAD:{UNITS}"
    declared = schedule_declared(_git("show", worker_ref))
    violations = find_freeze_violations(diff, schedule_is_declared=declared)
    for v in violations:
        sys.stderr.write(
            f"NODE-TICKET-CLOSER-FROZEN: {v}; the Temporal closer schedule is declared, "
            "build the feature in node_sprint_closer_effect instead\n"
        )
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
