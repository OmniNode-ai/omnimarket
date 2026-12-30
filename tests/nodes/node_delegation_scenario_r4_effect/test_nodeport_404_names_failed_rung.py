# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scenario R4 leg slow_then_healthy after the recorded NodePort 404 run (STATUS 2026-12-17T03:27:50Z).

The healthy rung's loopback port answered HTTP 404 from another service (a NodePort DNAT to the ingress), so attempt 1
timed out on r4-slow and attempt 2 failed provider_model_not_found on r4-healthy. The STATUS detail named only the first
attempt's cause; the leg result must name the rung that failed and its cause.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.handlers.delegation_readiness_probe import (
    ModelAttemptFact,
    ModelLegOutcome,
    ModelLegSpec,
    ScriptedLegTransport,
)
from omnimarket.models.model_delegation_scenario import EnumScenarioConclusion
from omnimarket.nodes.node_delegation_scenario_r4_effect.handlers.handler_scenario_r4 import (
    ModelScenarioR4RunCommand,
)
from tests.nodes.node_delegation_scenario_r4_effect.test_golden_chain_scenario_r4_effect import (
    build,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "delegation_readiness"
    / "nodeport_404_2026-12-17.json"
)


def _recorded_outcome(spec: ModelLegSpec) -> ModelLegOutcome:
    recorded = json.loads(FIXTURE.read_text(encoding="utf-8"))
    attempts = tuple(
        ModelAttemptFact(
            backend_id=row["backend_id"],
            failure_class=row["failure_cause"],
            accepted=False,
            http_status=row["http_status"],
        )
        for row in recorded["run_trace"]
    )
    return ModelLegOutcome(
        leg=spec.name,
        status=recorded["terminal"]["status"],
        terminal_failure_cause=recorded["terminal"]["failure_cause"],
        terminal_failure_reason=None,
        execution_duration_ms=1700,
        cost_savings_usd=None,
        final_answer="",
        attempts=attempts,
    )


def test_nodeport_404_leg_result_names_the_rung_that_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    handler, _rows, _events = build(tmp_path, ScriptedLegTransport)
    real = handler._run_leg

    def replay(spec: ModelLegSpec) -> ModelLegOutcome:
        if spec.name == "slow_then_healthy":
            return _recorded_outcome(spec)
        return real(spec)

    monkeypatch.setattr(handler, "_run_leg", replay)

    result = handler.handle(ModelScenarioR4RunCommand())

    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert "-slow_then_healthy_healthy_accepted" in result.assertions
    assert "r4-healthy" in result.detail
    assert "provider_model_not_found" in result.detail
    assert "404" in result.detail
