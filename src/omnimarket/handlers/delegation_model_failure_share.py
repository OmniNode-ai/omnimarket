# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The share of one model's attempts that were not answered, judged from attempt records (OMN-18925).

Pure: no I/O and no clock. The delegation health node and the delegation check scan both judge by these functions.
An attempt counts at most one reason: cut at the output length limit, then the time limit, then a provider HTTP error.
A quality-gate refusal of an answer is not counted: the model did answer.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from http import HTTPStatus

from omnimarket.enums.enum_delegation_failure_class import EnumDelegationFailureClass
from omnimarket.enums.enum_provider_finish_reason import EnumProviderFinishReason
from omnimarket.models.model_delegation_model_failure_share import (
    ModelModelAttemptCount,
    ModelModelFailureBound,
)

_HTTP_ERROR_MIN = HTTPStatus.BAD_REQUEST


def _text(record: Mapping[str, object], key: str) -> str:
    value = record.get(key)
    return value.strip() if isinstance(value, str) else ""


def _reason(record: Mapping[str, object]) -> str:
    """The one counted reason of an attempt, or empty when it counts none."""
    if (
        _text(record, "finish_reason") == EnumProviderFinishReason.LENGTH
        or record.get("truncated") is True
    ):
        return "length_cut"
    if _text(record, "failure_class") == EnumDelegationFailureClass.TIMEOUT:
        return "time_limit"
    status = record.get("http_status")
    if isinstance(status, int) and status >= _HTTP_ERROR_MIN:
        return "http_error"
    return ""


def tally_attempts(
    histories: Iterable[Sequence[Mapping[str, object]]],
) -> tuple[ModelModelAttemptCount, ...]:
    """Attempts per (model, backend) over the runs' attempt histories; a record naming neither is skipped."""
    seen: Counter[tuple[str, str]] = Counter()
    failed: Counter[tuple[str, str, str]] = Counter()
    for history in histories:
        for record in history:
            key = (_text(record, "model_id"), _text(record, "backend_id"))
            if not all(key):
                continue
            seen[key] += 1
            failed[(*key, _reason(record))] += 1
    return tuple(
        ModelModelAttemptCount(
            model=model,
            backend_id=backend_id,
            attempts=attempts,
            length_cut=failed[(model, backend_id, "length_cut")],
            http_error=failed[(model, backend_id, "http_error")],
            time_limit=failed[(model, backend_id, "time_limit")],
        )
        for (model, backend_id), attempts in sorted(seen.items())
    )


def over_bound(
    counts: Iterable[ModelModelAttemptCount], bound: ModelModelFailureBound
) -> tuple[ModelModelAttemptCount, ...]:
    """The counts with at least the minimum attempts whose unanswered share is at or above the bound."""
    return tuple(
        c
        for c in counts
        if c.attempts >= bound.min_attempts
        and c.not_answered * 100 >= c.attempts * bound.share_percent
    )


def describe(count: ModelModelAttemptCount) -> str:
    """The model, the backend, the share and the failures by reason."""
    share = round(100 * count.not_answered / count.attempts) if count.attempts else 0
    return (
        f"model {count.model} (backend {count.backend_id}): {count.not_answered} of "
        f"{count.attempts} attempts not answered ({share}%): length_cut={count.length_cut}, "
        f"http_error={count.http_error}, time_limit={count.time_limit}"
    )


__all__ = ["describe", "over_bound", "tally_attempts"]
