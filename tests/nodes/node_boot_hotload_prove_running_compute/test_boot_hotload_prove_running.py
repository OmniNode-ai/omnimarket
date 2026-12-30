# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for HandlerBootHotloadProveRunning — boot hot-load prove-running compute node.

Validates five items (W138 to W141, W150) against a runtime /ready JSON body and
optional parse counts, producing per-item RUNNING / NOT_RUNNING verdicts.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.models.boot_hotload.model_boot_hotload import (
    ModelBootHotloadRequest,
    ModelBootHotloadResult,
    ModelParseCounts,
)
from omnimarket.nodes.node_boot_hotload_prove_running_compute.handlers.handler_boot_hotload_prove_running import (
    HandlerBootHotloadProveRunning,
)

pytestmark = pytest.mark.unit

HANDLER = HandlerBootHotloadProveRunning()

FIXTURE_DIR = Path(__file__).parent / "fixtures"

# ---------------------------------------------------------------------------
# Helpers to build synthetic ready dicts
# ---------------------------------------------------------------------------


def _make_ca(
    *,
    required: list[str],
    attached: list[str],
    lazy_start: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a contract_attach block."""
    ca: dict[str, Any] = {
        "required_contracts": required,
        "attached_contracts": attached,
        "excluded_contracts": [],
        "failed_contracts": [],
        "not_ready_contracts": [],
        "pending_contracts": [],
        "phase": "ready",
        "ready": True,
        "summary": "",
    }
    if lazy_start is not None:
        ca["lazy_start"] = lazy_start
    return ca


def _make_ready(
    *,
    required: list[str],
    attached: list[str],
    lazy_start: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a minimal /ready JSON body with the supplemental_readiness block."""
    return {
        "status": "healthy",
        "version": "0.1.0",
        "details": {
            "is_running": True,
            "is_draining": False,
            "ready": True,
            "supplemental_readiness": {
                "contract_attach": _make_ca(
                    required=required,
                    attached=attached,
                    lazy_start=lazy_start,
                ),
                "heartbeat": {"consecutive_failures": 0, "ready": True},
            },
        },
    }


def _good_lazy_start(
    required: list[str],
    outside_contract: str,
) -> dict[str, Any]:
    """lazy_start block where one serving contract is outside the required set."""
    serving = [outside_contract]
    return {
        "dormant_contract_count": 0,
        "serving_contracts": serving,
        "serving_count": len(serving),
        "wake_failures": {},
    }


def _good_request(
    *,
    required: list[str] | None = None,
    attached: list[str] | None = None,
    outside: str = "lazy_extra",
    parse_counts: ModelParseCounts | None = None,
) -> ModelBootHotloadRequest:
    """Build a known-good request where all five items should be RUNNING."""
    req = required or ["alpha", "beta"]
    att = attached or list(req)
    lazy = _good_lazy_start(req, outside)
    ready = _make_ready(required=req, attached=att, lazy_start=lazy)
    return ModelBootHotloadRequest(
        target="dev",
        read_at="2026-12-15T00:00:00Z",
        ready=ready,
        parse_counts=parse_counts,
    )


# ---------------------------------------------------------------------------
# Test 1: Recorded dev readout fixture with parse_counts=None
# ---------------------------------------------------------------------------


def test_dev_fixture_with_no_parse_counts() -> None:
    """The recorded dev readout (1/5 attached, no parse counts) gives expected verdicts."""
    raw = json.loads(
        (FIXTURE_DIR / "dev_runtime_ready_2026-12-15.json").read_text(encoding="utf-8")
    )
    request = ModelBootHotloadRequest(
        target="dev",
        read_at="2026-12-15T00:00:00Z",
        ready=raw,
        parse_counts=None,
    )
    result = HANDLER.handle(request)

    assert result.target == "dev"
    assert result.read_at == "2026-12-15T00:00:00Z"
    assert len(result.items) == 5

    by_item = {item.item: item for item in result.items}

    # W138: boot_wired_equals_boot_set — 1 attached of 5 required → NOT_RUNNING
    w138 = by_item["W138"]
    assert w138.check == "boot_wired_equals_boot_set"
    assert w138.verdict == "NOT_RUNNING"
    assert w138.number == 1

    # W139: boot_parses_zero_yaml — parse_counts is None → NOT_RUNNING
    w139 = by_item["W139"]
    assert w139.check == "boot_parses_zero_yaml"
    assert w139.verdict == "NOT_RUNNING"
    assert w139.number is None
    assert "unread" in w139.observed

    # W140: first_request_loads_outside_boot_set — no lazy_start → NOT_RUNNING
    w140 = by_item["W140"]
    assert w140.check == "first_request_loads_outside_boot_set"
    assert w140.verdict == "NOT_RUNNING"
    assert w140.number is None
    assert "no lazy_start block" in w140.observed

    # W141: each_contract_parsed_once — parse_counts is None → NOT_RUNNING
    w141 = by_item["W141"]
    assert w141.check == "each_contract_parsed_once"
    assert w141.verdict == "NOT_RUNNING"
    assert w141.number is None
    assert "unread" in w141.observed

    # W150: boot_set_declared_by_overlay — 1 attached of 5 required → NOT_RUNNING
    w150 = by_item["W150"]
    assert w150.check == "boot_set_declared_by_overlay"
    assert w150.verdict == "NOT_RUNNING"
    assert w150.number == 1

    # Verify item ordering
    assert [item.item for item in result.items] == [
        "W138",
        "W139",
        "W140",
        "W141",
        "W150",
    ]


# ---------------------------------------------------------------------------
# Test 2: Known-good synthetic readout — all five RUNNING
# ---------------------------------------------------------------------------


def test_known_good_all_running() -> None:
    """A synthetic readout with matching sets, lazy_start outside, and clean parse counts."""
    required = ["alpha", "beta"]
    parse_counts = ModelParseCounts(
        boot_yaml_parses=0,
        by_contract={"alpha": 1, "beta": 1},
    )
    request = _good_request(
        required=required,
        attached=list(required),
        outside="lazy_extra",
        parse_counts=parse_counts,
    )
    result = HANDLER.handle(request)

    assert len(result.items) == 5
    for item in result.items:
        assert item.verdict == "RUNNING", (
            f"{item.item} ({item.check}) should be RUNNING"
        )

    # Spot-check numbers
    by_item = {item.item: item for item in result.items}
    assert by_item["W138"].number == 2  # len(attached)
    assert by_item["W139"].number == 0  # boot_yaml_parses == 0
    assert by_item["W140"].number == 1  # serving_count
    assert by_item["W141"].number == 1  # max(by_contract.values())
    assert by_item["W150"].number == 2  # len(attached)


# ---------------------------------------------------------------------------
# Test 3: Known-bad variant per item (parametrized)
# ---------------------------------------------------------------------------


def _base_good_kwargs() -> dict[str, Any]:
    """Return kwargs for a fully-RUNNING request."""
    return {
        "required": ["alpha", "beta"],
        "attached": ["alpha", "beta"],
        "outside": "lazy_extra",
        "parse_counts": ModelParseCounts(
            boot_yaml_parses=0,
            by_contract={"alpha": 1, "beta": 1},
        ),
    }


@pytest.mark.parametrize(
    ("mutate", "flipped"),
    [
        # W138: attached != required
        (
            lambda kw: {**kw, "attached": ["alpha"]},
            {"W138", "W150"},
        ),
        # W139: boot_yaml_parses > 0
        (
            lambda kw: {
                **kw,
                "parse_counts": ModelParseCounts(
                    boot_yaml_parses=3,
                    by_contract={"alpha": 1, "beta": 1},
                ),
            },
            {"W139"},
        ),
        # W140: no lazy_start block
        (
            lambda kw: {**kw, "outside": None},
            {"W140"},
        ),
        # W141: one contract parsed twice
        (
            lambda kw: {
                **kw,
                "parse_counts": ModelParseCounts(
                    boot_yaml_parses=0,
                    by_contract={"alpha": 2, "beta": 1},
                ),
            },
            {"W141"},
        ),
    ],
)
def test_known_bad_variant_flips_one_item(
    mutate: Any,
    flipped: set[str],
) -> None:
    """Each mutation flips exactly the targeted items (W138 and W150 read one fact) to NOT_RUNNING."""
    kwargs = _base_good_kwargs()
    mutated = mutate(kwargs)

    # Handle the W140 "no lazy_start" case by passing outside=None
    outside = mutated.get("outside")
    if outside is None:
        # Build a request without lazy_start
        req = mutated["required"]
        att = mutated["attached"]
        ready = _make_ready(required=req, attached=att, lazy_start=None)
        request = ModelBootHotloadRequest(
            target="dev",
            read_at="2026-12-15T00:00:00Z",
            ready=ready,
            parse_counts=mutated.get("parse_counts"),
        )
    else:
        request = _good_request(
            required=mutated["required"],
            attached=mutated["attached"],
            outside=outside,
            parse_counts=mutated.get("parse_counts"),
        )

    result = HANDLER.handle(request)
    for item in result.items:
        expected = "NOT_RUNNING" if item.item in flipped else "RUNNING"
        assert item.verdict == expected, f"{item.item} after flipping {flipped}"


# ---------------------------------------------------------------------------
# Test 4: Result rejects extra fields
# ---------------------------------------------------------------------------


def test_result_rejects_extra_fields() -> None:
    """ModelBootHotloadResult is frozen with extra=forbid."""
    with pytest.raises(ValidationError):
        ModelBootHotloadResult.model_validate(
            {
                "target": "dev",
                "read_at": "2026-12-15T00:00:00Z",
                "items": [],
                "unexpected_field": "should fail",
            }
        )
