# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27692: delegation receipts carry four token fields and a total."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

import omnimarket.nodes.node_delegation_receipt_usage_compute as node_package
from omnimarket.models.delegation.model_delegation_receipt_usage import (
    ModelDelegationReceiptUsageRequest,
)
from omnimarket.nodes.node_delegation_receipt_usage_compute.handlers.handler_delegation_receipt_usage import (
    HandlerDelegationReceiptUsage,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = (
    ROOT / "tests/fixtures/delegation_receipt_usage/claude_sonnet_2026_12_15_usage.json"
)


def _build(harness: str, usage: dict[str, object]):  # type: ignore[no-untyped-def]
    return HandlerDelegationReceiptUsage().handle(
        ModelDelegationReceiptUsageRequest(harness=harness, usage=usage)
    )


def test_delegation_receipt_cache_tokens() -> None:
    out = _build(
        "claude",
        {
            "input_tokens": 2,
            "output_tokens": 10,
            "cache_read_input_tokens": 15000,
            "cache_creation_input_tokens": 4084,
        },
    )
    assert (out.tokens_in, out.tokens_out, out.cache_read, out.cache_write) == (
        2,
        10,
        15000,
        4084,
    )
    assert out.cache_read + out.cache_write == 19084
    assert out.total_tokens == 2 + 10 + 15000 + 4084


def test_delegation_receipt_codex_cached_once() -> None:
    out = _build(
        "codex",
        {"input_tokens": 1000, "cached_input_tokens": 800, "output_tokens": 50},
    )
    assert out.tokens_in == 1000
    assert out.cache_read == 800
    assert out.total_tokens == 1050


def test_delegation_receipt_missing_cache_unknown() -> None:
    out = _build("claude", {"input_tokens": 5, "output_tokens": 7})
    assert out.cache_read == "UNKNOWN"
    assert out.cache_write == "UNKNOWN"
    assert out.total_complete is False
    assert out.total_tokens == 12
    out = _build(
        "claude",
        {
            "input_tokens": 5,
            "output_tokens": 7,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        },
    )
    assert out.cache_read == 0
    assert out.total_complete is True


def test_delegation_receipt_recorded_usage_block() -> None:
    recorded = json.loads(FIXTURE.read_text())
    out = _build(recorded["harness"], recorded["usage"])
    assert out.tokens_in == 2
    assert out.cache_read + out.cache_write == 19084  # type: ignore[operator]
    assert out.total_tokens == 2 + 311 + 19084


def test_delegation_token_total_readers() -> None:
    readers = [
        "src/omnimarket/handlers/handler_modelled_terminal_savings.py",
    ]
    for rel in readers:
        text = (ROOT / rel).read_text()
        assert not re.search(r"input_tokens\s*\+\s*\w*\.?output_tokens", text), rel


def test_contract_names_receipt_command_topic() -> None:
    contract = yaml.safe_load(
        (Path(node_package.__file__).parent / "contract.yaml").read_text()
    )
    topic = "onex.cmd.omnimarket.delegation-receipt-usage-requested.v1"
    assert contract["runtime_dispatch"]["command_topic"] == topic
    assert topic in contract["event_bus"]["subscribe_topics"]
