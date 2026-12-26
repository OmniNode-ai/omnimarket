# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two bounded decisions of the loop, each written by a lab model and held by the tests (OMN-28423)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence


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


__all__ = ["choose_failing_test", "keeps_answer"]
