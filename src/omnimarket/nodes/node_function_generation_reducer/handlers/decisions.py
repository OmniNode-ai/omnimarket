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
    """What the studies of one piece say: helps, hurts, tie, unclear or unmeasured.

    Each study is its paired score and its number of paired cases. No studies is unmeasured, and an
    unread ``min_cases`` leaves every measured piece unclear. Only studies with enough cases count;
    if none remain the state is unclear. If every kept score is above 0.5 the state is helps, if
    every kept score is below 0.5 it is hurts, and if every kept score equals 0.5 it is a tie.
    Any other mix is unclear. The reported value is the plain mean of the kept scores, or 0.5 for
    a tie.
    """
    if not studies:
        return ("unmeasured", None)
    if min_cases is None:
        return ("unclear", None)
    scores = [score for score, cases in studies if cases >= min_cases]
    if not scores:
        return ("unclear", None)
    mean = sum(scores) / len(scores)
    if all(score > 0.5 for score in scores):
        return ("helps", mean)
    if all(score < 0.5 for score in scores):
        return ("hurts", mean)
    if all(score == 0.5 for score in scores):
        return ("tie", 0.5)
    return ("unclear", None)


def known_studies(
    rows: Sequence[tuple[str, float, int]],
) -> list[tuple[float, int]]:
    """One (score, cases) per known study, in order of first appearance.

    Rows sharing a study id count as one study when they are all identical.
    A study whose rows differ in score or cases is unknown and is left out.
    """
    seen: dict[str, tuple[float, int]] = {}
    unknown: set[str] = set()
    for study_id, score, cases in rows:
        if study_id in unknown:
            continue
        value = (score, cases)
        if study_id in seen:
            if seen[study_id] != value:
                unknown.add(study_id)
                del seen[study_id]
        else:
            seen[study_id] = value
    return list(seen.values())


def identity_refusal(
    offered: Sequence[tuple[str, str]], trial_piece: str, reserved_prefix: str
) -> str:
    """Refusal reason for offered optional pieces, or an empty string when all is well."""
    for piece_id, _ in offered:
        if reserved_prefix and piece_id.startswith(reserved_prefix):
            return f"the piece id '{piece_id}' is reserved for a required piece"
    seen: set[str] = set()
    for piece_id, _ in offered:
        if piece_id in seen:
            return f"two optional pieces have the id '{piece_id}'"
        seen.add(piece_id)
    if trial_piece:
        matches = sum(
            1
            for piece_id, content_hash in offered
            if piece_id == trial_piece or content_hash == trial_piece
        )
        if matches == 0:
            return "the piece on trial is no optional piece of the run"
        if matches > 1:
            return f"the trial name '{trial_piece}' fits more than one piece"
    return ""


__all__ = [
    "choose_failing_test",
    "identity_refusal",
    "judge_trial",
    "keeps_answer",
    "known_studies",
    "measured_state",
    "overdue_calls",
]
