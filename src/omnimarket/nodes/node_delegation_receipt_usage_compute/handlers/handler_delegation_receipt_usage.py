# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler that computes delegation receipt usage from raw harness data."""

from __future__ import annotations

from typing import Any

from omnimarket.models.delegation.model_delegation_receipt_usage import (
    ModelDelegationReceiptUsage,
    ModelDelegationReceiptUsageRequest,
    UsageCount,
)

_UNKNOWN: UsageCount = "UNKNOWN"


def _object(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _count(value: object) -> UsageCount:
    if isinstance(value, bool):
        return _UNKNOWN
    if isinstance(value, int) and value >= 0:
        return value
    return _UNKNOWN


class HandlerDelegationReceiptUsage:
    """Computes ModelDelegationReceiptUsage from a request's raw usage dict."""

    def handle(
        self, request: ModelDelegationReceiptUsageRequest
    ) -> ModelDelegationReceiptUsage:
        usage = _object(request.usage)
        harness = request.harness

        tokens_in = _count(usage.get("input_tokens"))
        tokens_out = _count(usage.get("output_tokens"))

        counted: tuple[UsageCount, ...]
        if harness == "claude":
            cache_read = _count(usage.get("cache_read_input_tokens"))
            cache_write = _count(usage.get("cache_creation_input_tokens"))
            counted = (tokens_in, tokens_out, cache_read, cache_write)
        else:
            # Codex cached_input_tokens is a subset of input: counted once.
            cache_read = _count(usage.get("cached_input_tokens"))
            cache_write = _UNKNOWN
            counted = (tokens_in, tokens_out)
        known = [v for v in counted if isinstance(v, int)]
        total_tokens = sum(known)
        total_complete = len(known) == len(counted)

        return ModelDelegationReceiptUsage(
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            cache_read=cache_read,
            cache_write=cache_write,
            total_tokens=total_tokens,
            total_complete=total_complete,
        )
