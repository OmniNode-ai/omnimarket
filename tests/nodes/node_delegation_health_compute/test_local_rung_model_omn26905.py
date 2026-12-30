# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905: delegation health is DEGRADED while a local rung does not serve the model its own route declares.

The routing model lives in the settings store, so the check reads the rendered routing's local rungs (the health node's
``expected_rungs``), not a file, and compares each with what its endpoint lists as served.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_delegation_health_compute.handlers.handler_delegation_health import (
    HandlerDelegationHealth,
    load_rules,
)
from omnimarket.nodes.node_delegation_health_compute.models.model_delegation_health import (
    EnumDelegationHealthFindingKind,
    ModelDelegationHealthRequest,
    ModelDelegationHealthVerdict,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parent / "fixtures" / "recorded_2026_11_02T0001Z.json"
RULED = "Qwen4-35B-A3B"
KIND = EnumDelegationHealthFindingKind.LOCAL_RUNG_WRONG_MODEL


def _run(served: str, tier: str = "local") -> ModelDelegationHealthVerdict:
    payload: dict[str, Any] = dict(json.loads(FIXTURE.read_text())["request"])
    payload["lanes_running"] = 0
    payload["outcomes"] = None
    payload["expected_rungs"] = [
        {
            "tier": tier,
            "backend_id": "local-coder",
            "provider": "local",
            "model": RULED,
            "served_models": [served],
        }
    ]
    return HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest.model_validate(payload)
    )


def test_the_contract_declares_the_tier_and_never_a_model_literal() -> None:
    assert load_rules().required_local_tier == "local"
    assert (
        RULED
        not in (
            Path(__file__).parents[3]
            / "src/omnimarket/nodes/node_delegation_health_compute/contract.yaml"
        ).read_text()
    )


def test_an_unread_local_rung_is_said_in_the_verdict_not_judged_silently() -> None:
    payload: dict[str, Any] = dict(json.loads(FIXTURE.read_text())["request"])
    payload["expected_rungs"] = [
        {
            "tier": "local",
            "backend_id": "local-coder",
            "provider": "local",
            "model": RULED,
        }
    ]
    verdict = HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest.model_validate(payload)
    )
    assert [f for f in verdict.findings if f.kind == KIND] == []
    assert verdict.unread_rungs == ("local-coder",)
    assert any("local-coder" in line for line in verdict.not_judged)


def test_a_local_rung_serving_another_model_is_degraded_with_a_fix() -> None:
    verdict = _run("Qwen3.8-27B")
    findings = [f for f in verdict.findings if f.kind == KIND]
    assert len(findings) == 1
    assert "Qwen3.8-27B" in findings[0].reason
    assert RULED in findings[0].reason
    assert findings[0].fix
    assert verdict.exit_code == 1


def test_a_local_rung_serving_its_declared_model_has_no_such_finding() -> None:
    verdict = _run(RULED)
    assert [f for f in verdict.findings if f.kind == KIND] == []
    assert verdict.exit_code == 0


def test_a_rung_of_another_tier_is_not_judged_by_the_local_rule() -> None:
    assert [
        f for f in _run("glm-5.3", tier="cheap_frontier").findings if f.kind == KIND
    ] == []
