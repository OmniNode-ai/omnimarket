# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bounded decisions of the loop, each written by a lab model and held by the tests (OMN-28423)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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


def judge_trial(pairs: Sequence[tuple[bool, str, bool, str]]) -> tuple[float, bool]:
    """Paired score and whether all calls used one non-empty model."""
    if not pairs:
        return (0.5, False)
    passed_with = sum(1 for passed, _, _, _ in pairs if passed)
    passed_without = sum(1 for _, _, passed, _ in pairs if passed)
    score = 0.5 + (passed_with - passed_without) / (2 * len(pairs))
    models = {model for _, model, _, _ in pairs} | {model for _, _, _, model in pairs}
    return (score, len(models) == 1 and next(iter(models)) != "")


def measured_state(
    studies: Sequence[tuple[float, int]], min_cases: int | None
) -> tuple[str, float | None]:
    """What the studies of one piece say: helps, no_help, unclear or unmeasured.

    Each study is its paired score and its number of paired cases. An unread ``min_cases`` leaves every
    measured piece unclear. Only studies with enough cases count, and they must all say the same.
    """
    if not studies:
        return ("unmeasured", None)
    if min_cases is None:
        return ("unclear", None)
    scores = [score for score, cases in studies if cases >= min_cases]
    if len({score > 0.5 for score in scores}) != 1:
        return ("unclear", None)
    mean = sum(scores) / len(scores)
    return ("helps" if mean > 0.5 else "no_help", mean)


__all__ = [
    "choose_failing_test",
    "judge_trial",
    "keeps_answer",
    "measured_state",
    "overdue_calls",
]
