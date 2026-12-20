# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation receipt usage keeps cache tokens as their own fields and a single total."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.models.remote_lane_close import ModelRemoteLaneResultRequest
from omnimarket.nodes.node_remote_lane_close_compute.handlers import (
    HandlerRemoteLaneResult,
)

pytestmark = pytest.mark.unit


def _usage(engine: str, usage_block: dict[str, Any], kind: str) -> dict[str, Any]:
    event = {"type": kind, "usage": usage_block}
    result = HandlerRemoteLaneResult().handle(
        ModelRemoteLaneResultRequest(
            engine_exit_code=0,
            engine=engine,
            engine_output=[event],
            final_message="LANE_RESULT outcome=done\nDELEGATION delegated=1 codex=fixture",
        )
    )
    return result.model_dump(mode="json")["usage"]


def test_delegation_receipt_cache_tokens() -> None:
    # Shape of a Claude Code usage block: input 2, cache reads and writes sum to 19,084.
    usage = _usage(
        "claude",
        {
            "input_tokens": 2,
            "output_tokens": 311,
            "cache_read_input_tokens": 16_999,
            "cache_creation_input_tokens": 2_085,
        },
        "result",
    )
    assert usage["tokens_in"] == 2
    assert usage["tokens_out"] == 311
    assert usage["cache_read"] + usage["cache_write"] == 19_084
    assert usage["tokens_total"] == 2 + 311 + 16_999 + 2_085


def test_delegation_receipt_codex_cached_once() -> None:
    usage = _usage(
        "codex",
        {"input_tokens": 40, "output_tokens": 9, "cached_input_tokens": 13},
        "turn.completed",
    )
    assert usage["cache_read"] == 13
    assert usage["tokens_total"] == 40 + 9


@pytest.mark.parametrize(
    "missing", ["cache_read_input_tokens", "cache_creation_input_tokens"]
)
def test_delegation_receipt_missing_cache_unknown(missing: str) -> None:
    block = {
        "input_tokens": 2,
        "output_tokens": 311,
        "cache_read_input_tokens": 100,
        "cache_creation_input_tokens": 50,
    }
    del block[missing]
    usage = _usage("claude", block, "result")
    field = "cache_read" if missing.startswith("cache_read") else "cache_write"
    assert usage[field] == "UNKNOWN"
    assert usage["tokens_total"] == "UNKNOWN"
    assert usage["tokens_in"] == 2


def test_delegation_receipt_missing_cache_unknown_codex() -> None:
    usage = _usage("codex", {"input_tokens": 40, "output_tokens": 9}, "turn.completed")
    assert usage["cache_read"] == "UNKNOWN"
    assert usage["tokens_total"] == 49
