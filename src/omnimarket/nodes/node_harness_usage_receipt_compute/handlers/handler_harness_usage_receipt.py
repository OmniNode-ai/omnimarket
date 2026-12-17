# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a harness usage block into disjoint input, output and cache counts.

The harness receipt writer in the frozen internal plugin kept only
``input_tokens`` and ``output_tokens`` of a Claude usage block, so a run that
read and wrote through prompt caching reported a few tokens for tens of thousands.
A cache field the block does not carry is UNKNOWN (``None``), never 0.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_harness_usage_receipt_compute.models.model_harness_usage_receipt import (
    ModelHarnessUsageReceipt,
    ModelHarnessUsageRequest,
)


def _count(usage: dict[str, Any], key: str) -> int:
    value = usage.get(key)
    if value is None:
        return 0
    if type(value) is not int or value < 0:
        raise ValueError(f"usage {key} must be a non-negative integer")
    return value


def _count_or_unknown(usage: dict[str, Any], key: str) -> int | None:
    if usage.get(key) is None:
        return None
    return _count(usage, key)


def _receipt(
    input_tokens: int,
    output_tokens: int,
    cache_read: int | None,
    cache_write: int | None,
) -> ModelHarnessUsageReceipt:
    return ModelHarnessUsageReceipt(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        total_tokens=input_tokens
        + output_tokens
        + (cache_read or 0)
        + (cache_write or 0),
    )


def _read_anthropic(usage: dict[str, Any]) -> ModelHarnessUsageReceipt:
    return _receipt(
        _count(usage, "input_tokens"),
        _count(usage, "output_tokens"),
        _count_or_unknown(usage, "cache_read_input_tokens"),
        _count_or_unknown(usage, "cache_creation_input_tokens"),
    )


def _read_openai_cached_subset(usage: dict[str, Any]) -> ModelHarnessUsageReceipt:
    reported = _count(usage, "input_tokens")
    cache_read = _count_or_unknown(usage, "cached_input_tokens")
    if cache_read is not None and cache_read > reported:
        raise ValueError("cached_input_tokens exceeds input_tokens")
    return _receipt(
        reported - (cache_read or 0), _count(usage, "output_tokens"), cache_read, 0
    )


def _read_prompt_candidates(usage: dict[str, Any]) -> ModelHarnessUsageReceipt:
    return _receipt(_count(usage, "prompt"), _count(usage, "candidates"), None, None)


# Anthropic-shaped harnesses are looked up by name; any other harness is read by the
# shape of its usage block, never by an engine name.
_READERS = {
    "claude": _read_anthropic,
    "claude-glm": _read_anthropic,
}


def _read_by_shape(usage: dict[str, Any]) -> ModelHarnessUsageReceipt:
    if "prompt" in usage or "candidates" in usage:
        return _read_prompt_candidates(usage)
    return _read_openai_cached_subset(usage)


class HandlerHarnessUsageReceipt:
    """Anthropic input excludes cache; Codex input includes it and is split here."""

    def handle(self, request: ModelHarnessUsageRequest) -> ModelHarnessUsageReceipt:
        reader = _READERS.get(request.harness, _read_by_shape)
        return reader(request.usage)
