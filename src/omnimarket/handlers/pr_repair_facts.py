# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts a repair line is made from, shared by the two sources that make one (OMN-28003 AC10, OMN-28126 AC8).

Both name the line ``q-pr-<repo>-<number>-<head>``, so a change and head gets one line whichever source sees it first.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

TICKET_PATTERN = re.compile(r"(?<![\w-])OMN-\d+", re.IGNORECASE)
CRITERION_LINE = re.compile(
    r"^[ \t]*[-*][ \t]*\[[ xX]\][ \t]*AC\d+[ \t]*:[ \t]*\S.*$", re.MULTILINE
)
CLOSED_TICKET_TYPES = frozenset({"completed", "canceled", "duplicate"})
HELD_CLASSES = frozenset({"held-excluded"})
#: The name every repair line of a pull request starts with.
LANE_PREFIX = "q-pr-"


def failing_checks(record: Mapping[str, Any]) -> tuple[str, ...]:
    """The checks a watcher record names as failed; a cancelled check is not a failure."""
    facts = (record.get("ci") or {}).get("red_facts") or ()
    return tuple(
        sorted({str(each[0]) for each in facts if str(each[1]).lower() != "cancelled"})
    )


def criterion_lines(issue: Mapping[str, Any]) -> tuple[str, ...] | None:
    """The ticket's checkbox criterion lines; None when its description was not read, which is not the same as none."""
    description = issue.get("description")
    if description is None:
        return None
    return tuple(line.strip() for line in CRITERION_LINE.findall(str(description)))


def repair_lane_name(repo: str, number: str, head: str) -> str:
    return f"{LANE_PREFIX}{repo.lower().replace('_', '-')}-{number}-{head[:8]}"


__all__ = [
    "CLOSED_TICKET_TYPES",
    "CRITERION_LINE",
    "HELD_CLASSES",
    "LANE_PREFIX",
    "TICKET_PATTERN",
    "criterion_lines",
    "failing_checks",
    "repair_lane_name",
]
