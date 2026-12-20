# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099: an agent model call that did not go through delegation is a typed DEGRADED finding.

RULING 2026-12-12T18:29:52Z: every agent model call goes through our own delegation. The caller reads the model
calls the hook events recorded (``AssistantUsage`` events, one per model) and passes them as ``hook_model_calls``;
the delegation events per model are the request's own ``models``. A model the hooks saw more often than the
delegation table did, in the same window, has calls that went around delegation. The known bad answer is the
recorded 2026-11-02 request with hook calls above its delegation events; the same request with every hook call
matched by a delegation event is the known good one.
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
KIND = EnumDelegationHealthFindingKind.AGENT_CALL_OUTSIDE_DELEGATION
MODEL = "claude-fable-5-2"


def _run(
    hook_window: int | None, delegated_window: int, **over: Any
) -> ModelDelegationHealthVerdict:
    payload: dict[str, Any] = dict(json.loads(FIXTURE.read_text())["request"])
    payload["lanes_running"] = 0
    payload["outcomes"] = None
    payload["models"] = [
        *payload["models"],
        {"model": MODEL, "counts": {"h1": 0, "window": delegated_window, "h24": 0}},
    ]
    if hook_window is not None:
        payload["hook_model_calls"] = [
            {"model": MODEL, "counts": {"h1": 0, "window": hook_window, "h24": 0}}
        ]
    payload.update(over)
    return HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest.model_validate(payload)
    )


def _findings(verdict: ModelDelegationHealthVerdict) -> list[Any]:
    return [f for f in verdict.findings if f.kind == KIND]


def test_hook_calls_above_delegation_events_are_degraded_with_a_fix() -> None:
    verdict = _run(hook_window=7, delegated_window=4)
    findings = _findings(verdict)
    assert len(findings) == 1
    assert MODEL in findings[0].reason
    assert "3" in findings[0].reason
    assert findings[0].fix
    assert verdict.exit_code == 1


def test_every_hook_call_matched_by_a_delegation_event_has_no_finding() -> None:
    verdict = _run(hook_window=4, delegated_window=4)
    assert _findings(verdict) == []
    assert verdict.exit_code == 0


def test_hook_calls_with_no_delegation_row_at_all_are_all_outside() -> None:
    payload: dict[str, Any] = dict(json.loads(FIXTURE.read_text())["request"])
    payload["hook_model_calls"] = [
        {"model": "claude-opus-5-5", "counts": {"window": 5}}
    ]
    verdict = HandlerDelegationHealth().handle(
        ModelDelegationHealthRequest.model_validate(payload)
    )
    findings = _findings(verdict)
    assert len(findings) == 1
    assert "claude-opus-5-5" in findings[0].reason


def test_no_hook_read_is_said_in_the_verdict_not_judged_silently() -> None:
    verdict = _run(hook_window=None, delegated_window=4)
    assert _findings(verdict) == []
    assert any("hook" in line for line in verdict.not_judged)


def test_the_tolerance_is_a_contract_rule_that_defaults_to_zero() -> None:
    assert load_rules().agent_call_outside_delegation_max == 0
