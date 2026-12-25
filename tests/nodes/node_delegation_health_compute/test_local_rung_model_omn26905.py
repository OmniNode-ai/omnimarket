# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26905: delegation health is DEGRADED while the first ordinary local rung is not the ruled model.

RULING 2026-12-04T17:21:31Z ("Yes use it for real tasks") and RULING 2026-12-06T16:41:41Z ("yes everything should go
to qwen 4 ... the goal is to remove Quinn and inkling") rule that ordinary local delegation is answered by
Qwen4-35B-A3B. The routing model lives in the settings store, so the check reads the rendered routing's first local
rung (the health node's ``expected_rungs``), not a file. The recorded 2026-11-02 rung named Qwen3.8-27B (the known bad
answer); the same rung renamed to the ruled model is the known good one.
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


def _run(model: str, tier: str = "local") -> ModelDelegationHealthVerdict:
    payload: dict[str, Any] = dict(json.loads(FIXTURE.read_text())["request"])
    payload["lanes_running"] = 0
    payload["required_local_model"] = RULED
    payload["outcomes"] = None
    payload["expected_rungs"] = [
        {
            "tier": tier,
            "backend_id": "local-coder",
            "provider": "local",
            "model": model,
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


def test_no_ruled_model_passed_is_said_in_the_verdict_not_judged_silently() -> None:
    payload: dict[str, Any] = dict(json.loads(FIXTURE.read_text())["request"])
    verdict = HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest.model_validate(payload)
    )
    assert [f for f in verdict.findings if f.kind == KIND] == []
    assert any("ruled model" in line for line in verdict.not_judged)


def test_a_local_rung_on_the_old_model_is_degraded_with_a_fix() -> None:
    verdict = _run("Qwen3.8-27B")
    findings = [f for f in verdict.findings if f.kind == KIND]
    assert len(findings) == 1
    assert "Qwen3.8-27B" in findings[0].reason
    assert RULED in findings[0].reason
    assert findings[0].fix
    assert verdict.exit_code == 1


def test_a_local_rung_on_the_ruled_model_has_no_such_finding() -> None:
    verdict = _run(RULED)
    assert [f for f in verdict.findings if f.kind == KIND] == []
    assert verdict.exit_code == 0


def test_a_rung_of_another_tier_is_not_judged_by_the_local_rule() -> None:
    assert [
        f for f in _run("glm-5.3", tier="cheap_frontier").findings if f.kind == KIND
    ] == []
