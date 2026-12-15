# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Build a delegation receipt's usage from a native Claude or Codex usage block."""

from __future__ import annotations

from omnimarket.models.delegation.model_delegation_receipt_usage import (
    ModelDelegationReceiptUsage,
    ModelDelegationReceiptUsageRequest,
    TokenCount,
)

_CLAUDE_KEYS = {
    "tokens_in": "input_tokens",
    "tokens_out": "output_tokens",
    "cache_read": "cache_read_input_tokens",
    "cache_write": "cache_creation_input_tokens",
}
_CODEX_KEYS = {
    "tokens_in": "input_tokens",
    "tokens_out": "output_tokens",
    "cache_read": "cached_input_tokens",
    "cache_write": "cache_write_input_tokens",
}


def _count(value: object) -> TokenCount:
    return value if type(value) is int and value >= 0 else "UNKNOWN"


class HandlerDelegationReceiptUsage:
    """Pure: reads one usage block, writes four counts and a total."""

    def handle(
        self, request: ModelDelegationReceiptUsageRequest
    ) -> ModelDelegationReceiptUsage:
        codex = request.engine == "codex"
        keys = _CODEX_KEYS if codex else _CLAUDE_KEYS
        counts = {name: _count(request.usage.get(key)) for name, key in keys.items()}
        # Codex cached input is inside input_tokens; Claude cache is outside it.
        # Codex reports no cache-write counter, so its total is input plus output.
        parts = ["tokens_in", "tokens_out"]
        if not codex:
            parts += ["cache_read", "cache_write"]
        values = [counts[name] for name in parts]
        total: TokenCount = (
            "UNKNOWN"
            if any(value == "UNKNOWN" for value in values)
            else sum(value for value in values if isinstance(value, int))
        )
        return ModelDelegationReceiptUsage(
            engine=request.engine, total_tokens=total, **counts
        )
