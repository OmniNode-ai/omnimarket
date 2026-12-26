# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounded decisions of the loop, each written by a lab model and held by the tests (OMN-28423)."""

from __future__ import annotations

from collections import deque
from collections.abc import Collection, Mapping, Sequence
from datetime import datetime


def keeps_answer(
    before: frozenset[str],
    after: frozenset[str],
    asked: str | None,
    seen: frozenset[frozenset[str]],
) -> bool:
    """Progress: more tests pass, or as many with the asked one among them in a set not seen before."""
    if len(after) > len(before):
        return True
    if len(after) == len(before) and asked in after and after not in seen:
        return True
    return False


def choose_failing_test(failing: Sequence[str], asked: Mapping[str, int]) -> str:
    """The failing test asked about least often, by name when equal."""
    return min(failing, key=lambda test_id: (asked.get(test_id, 0), test_id))


def proven_by(
    passed: frozenset[str], wrong_failures: Mapping[str, str]
) -> frozenset[str]:
    """Checks a correct body passed and a wrong body failed at their own assertion."""
    return frozenset(
        check_id for check_id in passed if wrong_failures.get(check_id) == "assertion"
    )


def reaching(target: str, calls: Mapping[str, Collection[str]]) -> frozenset[str]:
    """The target and every function that reaches it, directly or through others."""
    callers: dict[str, list[str]] = {}
    for caller, callees in calls.items():
        for callee in callees:
            callers.setdefault(callee, []).append(caller)
    visited = {target}
    queue = deque([target])
    while queue:
        for caller in callers.get(queue.popleft(), []):
            if caller not in visited:
                visited.add(caller)
                queue.append(caller)
    return frozenset(visited)


def overdue_calls(
    waiting: Mapping[str, datetime | None], now: datetime, limit_seconds: int
) -> tuple[list[str], list[str]]:
    """Calls a tick sees for the first time, and calls unanswered for the stored time."""
    to_stamp: list[str] = []
    expired: list[str] = []
    for call_id, value in waiting.items():
        if value is None:
            to_stamp.append(call_id)
        elif (now - value).total_seconds() >= limit_seconds:
            expired.append(call_id)
    return (to_stamp, expired)


__all__ = [
    "choose_failing_test",
    "keeps_answer",
    "overdue_calls",
    "proven_by",
    "reaching",
]
