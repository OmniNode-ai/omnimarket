#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Temporal sprint closer wiring guard (OMN-25487).

RULING 2026-12-04T23:25:03Z: the Temporal closer replaces the ticket closer, so the
closer must stay served by the Temporal worker unit. This guard fails when

* the worker unit contract (``node_temporal_health_alarm_effect``) no longer lists the
  ``sprint-closer`` worker on task queue ``onex-sprint-closer`` with the closer module and
  the ``worker`` verb;
* the closer module no longer exists;
* the closer CLI loses the ``worker``, ``schedule`` or ``seen-running`` verb the 2 hour
  schedule and the SEEN RUNNING signal run depend on.

Filesystem and YAML reads only; nothing is imported.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
UNITS = "src/omnimarket/nodes/node_temporal_health_alarm_effect/contract.yaml"
CLI = "src/omnimarket/nodes/node_sprint_closer_effect/runtime_sprint_closer.py"
MODULE = "omnimarket.nodes.node_sprint_closer_effect"
TASK_QUEUE = "onex-sprint-closer"
VERBS = ("worker", "schedule", "seen-running")


def find_violations(root: Path) -> list[str]:
    out: list[str] = []
    units = root / UNITS
    if not units.is_file():
        return [f"{UNITS} is missing"]
    data: Any = yaml.safe_load(units.read_text())
    served = (data.get("worker") or {}).get("also_serves") or []
    entry = next((e for e in served if e.get("name") == "sprint-closer"), None)
    if entry is None:
        out.append(f"{UNITS}: worker.also_serves has no sprint-closer entry")
    else:
        if entry.get("task_queue") != TASK_QUEUE:
            out.append(f"{UNITS}: sprint-closer task_queue is not {TASK_QUEUE}")
        if entry.get("module") != MODULE:
            out.append(f"{UNITS}: sprint-closer module is not {MODULE}")
        args = entry.get("args") or []
        if not args or args[0] != "worker":
            out.append(f"{UNITS}: sprint-closer args do not start with worker")
    init = root / "src" / Path(*MODULE.split(".")) / "__init__.py"
    if not init.is_file():
        out.append(f"module {MODULE} does not resolve")
    cli = root / CLI
    text = cli.read_text() if cli.is_file() else ""
    loop = re.search(r"for verb in \(([^)]*)\)", text)
    declared = loop.group(1) if loop else ""
    out.extend(
        f"{CLI}: CLI verb {verb} is missing from the verb loop"
        for verb in VERBS
        if f'"{verb}"' not in declared
    )
    return out


def main() -> int:
    violations = find_violations(REPO_ROOT)
    for v in violations:
        print(f"SPRINT-CLOSER-TEMPORAL-WIRING: {v}", file=sys.stderr)
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main())
