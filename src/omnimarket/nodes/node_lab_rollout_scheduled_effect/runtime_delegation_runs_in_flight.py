# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation runs one runtime copy has in flight, read from that copy's own log (OMN-28296).

``... runtime_delegation_runs_in_flight [--ended RUN_ID ...] < LOG`` prints one JSON list, oldest run first. An update
that must not cut a run switches only when the list is empty.

A run opens when its command is dispatched and ends at the decision ``accept`` or ``terminate``, or when its failure is
published. The decision ``climb`` is not an end: the run goes on with the next model. On 2026-12-26 a hand-made count
read it as an end and an update cut a run it had counted as finished. A run may stop without an end line of its own,
after its last climb or when it is refused before any model. It stays in the list until the caller names it with
``--ended``, from the terminal row of the work record: the list may be too long, never too short.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Collection, Iterable
from typing import TextIO

_RUN = r"correlation_id=([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})"
_ANY_RUN = re.compile(_RUN)
_OPENS = re.compile(
    r"Command dispatched: node=node_delegate_skill_orchestrator " + _RUN
)
_DECISION = re.compile(r"delegation acceptance decision: decision=(\S+)")
_ENDS = frozenset({"accept", "terminate"})
_FAILURE_PUBLISHED = "metric_name=boundary_failure_terminalized"


def runs_in_flight(
    lines: Iterable[str], ended: Collection[str] = ()
) -> list[dict[str, str]]:
    """The runs that opened in ``lines`` and did not end, with the time and the last decision of each."""
    open_runs: dict[str, dict[str, str]] = {}
    for line in lines:
        opened = _OPENS.search(line)
        if opened is not None:
            run_id = opened.group(1)
            open_runs[run_id] = {
                "run_id": run_id,
                "opened": line[:19],
                "last_decision": "",
            }
            continue
        named = _ANY_RUN.search(line)
        if named is None or named.group(1) not in open_runs:
            continue
        decided = _DECISION.search(line)
        if (
            decided is not None and decided.group(1) in _ENDS
        ) or _FAILURE_PUBLISHED in line:
            del open_runs[named.group(1)]
        elif decided is not None:
            open_runs[named.group(1)]["last_decision"] = decided.group(1)
    return [run for run_id, run in open_runs.items() if run_id not in ended]


def main(argv: list[str] | None = None, *, log: TextIO | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ended", action="append", default=[], metavar="RUN_ID")
    args = parser.parse_args(argv)
    found = runs_in_flight(sys.stdin if log is None else log, args.ended)
    sys.stdout.write(json.dumps(found) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
