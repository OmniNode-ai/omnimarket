# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The alarm's one command, the runtime of this node.

``python -m omnimarket.nodes.node_advisory_red_alarm_compute.runtime_advisory_red_alarm``

``--state-file`` is the PR watcher's snapshot: the red checks of every open pull
request and each base branch's required contexts, for every repository it holds.
``--rows`` is a JSON list of ``{repo, pr, check, refusal_text}``; a red with no
row is grouped as unread. The answer is one JSON object: ``result`` (groups and
findings) and ``unjudged``, the pull requests whose base settings the watcher
could not read. Exit 0 when the alarm ran, 69 when an input cannot be read.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_advisory_red_alarm_compute.adapters.input_files import (
    read_state,
    read_texts,
)
from omnimarket.nodes.node_advisory_red_alarm_compute.handlers.handler_advisory_red_alarm import (
    HandlerAdvisoryRedAlarm,
)
from omnimarket.nodes.node_advisory_red_alarm_compute.models import (
    ModelAdvisoryRedAlarmRequest,
    ModelAdvisoryRedRow,
)

EXIT_UNREADABLE = 69


def _required_contexts(
    settings: dict[str, Any], repo: str, base: str
) -> set[str] | None:
    """The base branch's required contexts, or None when the watcher did not read them."""
    branch = ((settings.get(repo) or {}).get("branches") or {}).get(base) or {}
    if branch.get("protection") not in ("protected", "unprotected") or not branch.get(
        "rules_read"
    ):
        return None
    return set(branch.get("contexts") or ()) | set(branch.get("rule_contexts") or ())


def rows_from_state(
    state: dict[str, Any], texts: dict[tuple[str, int, str], str]
) -> tuple[list[ModelAdvisoryRedRow], list[str]]:
    """One row per red check of each open pull request, and the pull requests not judged."""
    rows: list[ModelAdvisoryRedRow] = []
    unjudged: list[str] = []
    for ref, pull in sorted((state.get("prs") or {}).items()):
        facts = pull.get("facts") or {}
        reds = (pull.get("ci") or {}).get("red") or ()
        if facts.get("state") != "OPEN" or not reds:
            continue
        repo, number = str(facts["repo"]), int(facts["number"])
        required = _required_contexts(
            state.get("settings") or {}, repo, str(facts.get("base") or "")
        )
        if required is None:
            unjudged.append(ref)
            continue
        rows.extend(
            ModelAdvisoryRedRow(
                repo=repo,
                pr=number,
                check=check,
                required=check in required,
                refusal_text=texts.get((repo, number, check), ""),
            )
            for check in reds
        )
    return rows, unjudged


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="node_advisory_red_alarm_compute")
    parser.add_argument("--state-file", required=True, type=Path)
    parser.add_argument("--rows", type=Path)
    parser.add_argument("--threshold", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        state = read_state(args.state_file)
        rows, unjudged = rows_from_state(
            state, read_texts(args.rows) if args.rows else {}
        )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        sys.stderr.write(f"input unreadable: {type(exc).__name__}: {exc}\n")
        return EXIT_UNREADABLE
    request = ModelAdvisoryRedAlarmRequest(rows=tuple(rows))
    if args.threshold is not None:
        request = ModelAdvisoryRedAlarmRequest(
            rows=tuple(rows), threshold=args.threshold
        )
    handler = HandlerAdvisoryRedAlarm()
    result = handler.handle(request)
    sys.stdout.write(
        json.dumps(
            {"result": result.model_dump(mode="json"), "unjudged": unjudged}, indent=2
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
