# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A harness receipt carries input, output, cache read and cache write tokens apart.

The Claude usage block below is the recorded one from a Sonnet delegation through
the Claude Code harness: ``input_tokens`` is 2 and the 19,084 tokens the run read
and wrote through prompt caching sit in the two cache fields. A receipt that reads
only ``input_tokens`` reports 2 for the whole run.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_harness_usage_receipt_compute import (
    NodeHarnessUsageReceiptCompute,
)
from omnimarket.nodes.node_harness_usage_receipt_compute.models.model_harness_usage_receipt import (
    ModelHarnessUsageReceipt,
    ModelHarnessUsageRequest,
)

pytestmark = pytest.mark.unit

RECORDED_CLAUDE_USAGE = {
    "input_tokens": 2,
    "cache_creation_input_tokens": 4201,
    "cache_read_input_tokens": 14883,
    "output_tokens": 311,
    "service_tier": "standard",
}


def _handle(harness: str, usage: dict[str, object]) -> ModelHarnessUsageReceipt:
    return NodeHarnessUsageReceiptCompute().handle(
        ModelHarnessUsageRequest(harness=harness, usage=usage)
    )


def test_delegation_receipt_cache_tokens_are_separate_fields_with_a_total() -> None:
    receipt = _handle("claude", RECORDED_CLAUDE_USAGE)
    assert receipt.input_tokens == 2
    assert receipt.output_tokens == 311
    assert receipt.cache_read_tokens == 14883
    assert receipt.cache_write_tokens == 4201
    assert receipt.total_tokens == 2 + 311 + 14883 + 4201
    assert receipt.cache_read_tokens + receipt.cache_write_tokens == 19084


def test_claude_glm_reads_the_same_block() -> None:
    assert _handle("claude-glm", RECORDED_CLAUDE_USAGE) == _handle(
        "claude", RECORDED_CLAUDE_USAGE
    )


def test_delegation_receipt_missing_cache_unknown() -> None:
    receipt = _handle("claude", {"input_tokens": 7, "output_tokens": 3})
    assert receipt.input_tokens == 7
    assert receipt.cache_read_tokens is None
    assert receipt.cache_write_tokens is None
    assert receipt.total_tokens == 10
    codex = _handle("codex", {"input_tokens": 10, "output_tokens": 3})
    assert codex.cache_read_tokens is None
    explicit = _handle(
        "claude",
        {"input_tokens": 1, "output_tokens": 1, "cache_read_input_tokens": 0},
    )
    assert explicit.cache_read_tokens == 0
    assert explicit.cache_write_tokens is None


def test_delegation_receipt_recorded_usage_block() -> None:
    fixture = json.loads(
        (
            Path(__file__).parents[2]
            / "fixtures"
            / "harness_usage"
            / "claude_sonnet_2026-12-15_usage.json"
        ).read_text()
    )
    receipt = _handle(fixture["harness"], fixture["usage"])
    assert receipt.input_tokens == 2
    assert (receipt.cache_read_tokens or 0) + (receipt.cache_write_tokens or 0) == 19084
    assert receipt.total_tokens == 2 + 311 + 19084


def test_delegation_receipt_codex_cached_once_split_from_input() -> None:
    receipt = _handle(
        "codex",
        {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50},
    )
    assert receipt.input_tokens == 200
    assert receipt.cache_read_tokens == 800
    assert receipt.cache_write_tokens == 0
    assert receipt.total_tokens == 1050


def test_gemini_reads_prompt_and_candidates() -> None:
    receipt = _handle("gemini-vertex", {"prompt": 40, "candidates": 9})
    assert (receipt.input_tokens, receipt.output_tokens, receipt.total_tokens) == (
        40,
        9,
        49,
    )


def test_a_negative_or_boolean_count_is_refused() -> None:
    with pytest.raises(ValueError, match="non-negative"):
        _handle("claude", {"input_tokens": -1})
    with pytest.raises(ValueError, match="non-negative"):
        _handle("claude", {"input_tokens": True})


def test_receipt_total_must_equal_the_parts() -> None:
    with pytest.raises(ValidationError):
        ModelHarnessUsageReceipt(
            input_tokens=2,
            output_tokens=1,
            cache_read_tokens=1,
            cache_write_tokens=1,
            total_tokens=2,
        )


def test_contract_publishes_the_built_event_topic() -> None:
    import yaml

    from omnimarket.nodes import node_harness_usage_receipt_compute as pkg

    contract = yaml.safe_load((Path(pkg.__file__).parent / "contract.yaml").read_text())
    built = "onex.evt.omnimarket.harness-usage-receipt-built.v1"
    assert contract["terminal_event"] == built
    assert contract["event_bus"]["publish_topics"] == [built]
