# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation receipt usage: cache tokens are separate fields with one total."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from omnimarket.models.delegation.model_delegation_receipt_usage import (
    ModelDelegationReceiptUsage,
    ModelDelegationReceiptUsageRequest,
)
from omnimarket.nodes.node_delegation_receipt_usage_compute.handlers.handler_delegation_receipt_usage import (
    HandlerDelegationReceiptUsage,
)

REPO = Path(__file__).resolve().parents[3]
FIXTURE = REPO / "tests/fixtures/delegation_receipt/claude_sonnet_2026_12_15_usage.json"


def _build(engine: str, usage: dict[str, Any]) -> ModelDelegationReceiptUsage:
    return HandlerDelegationReceiptUsage().handle(
        ModelDelegationReceiptUsageRequest(engine=engine, usage=usage)
    )


def test_delegation_receipt_cache_tokens() -> None:
    receipt = _build(
        "claude",
        {
            "input_tokens": 2,
            "output_tokens": 10,
            "cache_read_input_tokens": 15000,
            "cache_creation_input_tokens": 4084,
        },
    )
    assert receipt.tokens_in == 2
    assert receipt.tokens_out == 10
    assert receipt.cache_read == 15000
    assert receipt.cache_write == 4084
    assert receipt.total_tokens == 2 + 10 + 15000 + 4084


def test_delegation_receipt_codex_cached_once() -> None:
    receipt = _build(
        "codex",
        {"input_tokens": 1000, "cached_input_tokens": 900, "output_tokens": 50},
    )
    assert receipt.tokens_in == 1000
    assert receipt.cache_read == 900
    assert receipt.total_tokens == 1050


def test_delegation_receipt_missing_cache_unknown() -> None:
    receipt = _build("claude", {"input_tokens": 2, "output_tokens": 10})
    assert receipt.cache_read == "UNKNOWN"
    assert receipt.cache_write == "UNKNOWN"
    assert receipt.total_tokens == "UNKNOWN"
    dumped = receipt.model_dump()
    assert dumped["cache_read"] != 0
    assert dumped["cache_write"] != 0
    assert receipt.metrics()["input_tokens"] == 2


def test_delegation_receipt_recorded_usage_block() -> None:
    usage = json.loads(FIXTURE.read_text())["usage"]
    receipt = _build("claude", usage)
    assert receipt.tokens_in == 2
    assert isinstance(receipt.cache_read, int)
    assert isinstance(receipt.cache_write, int)
    assert receipt.cache_read + receipt.cache_write == 19084
    assert receipt.total_tokens == 2 + usage["output_tokens"] + 19084
    assert receipt.total_tokens != receipt.tokens_in + receipt.tokens_out


def test_delegation_receipt_node_names_command_topic() -> None:
    contract = yaml.safe_load(
        (
            REPO
            / "src/omnimarket/nodes/node_delegation_receipt_usage_compute/contract.yaml"
        ).read_text()
    )
    assert contract["runtime_dispatch"]["command_topic"].startswith("onex.cmd.")


def test_delegation_token_total_readers() -> None:
    """No omnimarket reader of harness metrics adds input and output alone."""
    pattern = re.compile(
        r"metrics\.input_tokens\s*\+\s*(?:event\.)?metrics\.output_tokens"
    )
    offenders = [
        str(path.relative_to(REPO))
        for path in (REPO / "src/omnimarket").rglob("*.py")
        if pattern.search(path.read_text())
    ]
    assert offenders == []
