# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a harness usage block into disjoint input, output and cache counts.

The harness receipt writer in the frozen internal plugin kept only
``input_tokens`` and ``output_tokens`` of a Claude usage block, so a run that
read and wrote through prompt caching reported a few tokens for tens of thousands.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_harness_usage_receipt_compute.models.model_harness_usage_receipt import (
    ModelHarnessUsageReceipt,
    ModelHarnessUsageRequest,
)

_CLAUDE = ("claude", "claude-glm")


def _count(usage: dict[str, Any], key: str) -> int:
    value = usage.get(key)
    if value is None:
        return 0
    if type(value) is not int or value < 0:
        raise ValueError(f"usage {key} must be a non-negative integer")
    return value


class HandlerHarnessUsageReceipt:
    """Anthropic input excludes cache; Codex input includes it and is split here."""

    def handle(self, request: ModelHarnessUsageRequest) -> ModelHarnessUsageReceipt:
        usage = request.usage
        cache_write = 0
        if request.harness in _CLAUDE:
            input_tokens = _count(usage, "input_tokens")
            output_tokens = _count(usage, "output_tokens")
            cache_read = _count(usage, "cache_read_input_tokens")
            cache_write = _count(usage, "cache_creation_input_tokens")
        elif request.harness == "codex":
            reported = _count(usage, "input_tokens")
            cache_read = _count(usage, "cached_input_tokens")
            if cache_read > reported:
                raise ValueError("cached_input_tokens exceeds input_tokens")
            input_tokens = reported - cache_read
            output_tokens = _count(usage, "output_tokens")
        else:
            input_tokens = _count(usage, "prompt")
            output_tokens = _count(usage, "candidates")
            cache_read = 0
        return ModelHarnessUsageReceipt(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            total_tokens=input_tokens + output_tokens + cache_read + cache_write,
        )
