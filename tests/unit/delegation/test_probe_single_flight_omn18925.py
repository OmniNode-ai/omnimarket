# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: probe-provenance requests run through a per-check single flight.

Measured 2026-12-12 from 20:10Z: the automated delegation check sent 26 identical
"Reply with exactly the word: alive" requests a minute and each held a lab slot up
to 300 s, so real lane work queued behind them and ended ``queue_budget_exhausted``.
Synthetic requests for one check now start one run per minimum interval, and only
while no organic request is in flight.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.delegation.wire import (
    EnumDelegationTerminalFailureCause,
    ModelDelegationProvenance,
)

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.probe_admission import (
    PROBE_NOT_ADMITTED_PREFIX,
    ProbeAdmission,
    is_probe,
    probe_check_key,
)

pytestmark = pytest.mark.unit


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def _probe(
    prompt: str = "Reply with exactly the word: alive",
) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt=prompt,
        task_type="document",
        source="claude-code",
        correlation_id=uuid4(),
        provenance=ModelDelegationProvenance(
            source="claude-code",
            traffic_class="synthetic",
            source_surface="readiness_probe",
        ),
    )


def _organic() -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt="summarise the log",
        task_type="document",
        source="claude-code",
        correlation_id=uuid4(),
    )


def test_fifty_queued_probe_requests_for_one_check_start_one_run() -> None:
    admission = ProbeAdmission(min_interval_seconds=300, clock=_Clock())
    verdicts = [admission.admit(_probe()) for _ in range(50)]
    assert sum(v.admitted for v in verdicts) == 1
    assert verdicts[0].admitted is True


def test_a_different_check_is_its_own_flight() -> None:
    admission = ProbeAdmission(min_interval_seconds=300, clock=_Clock())
    assert admission.admit(_probe("check one")).admitted
    assert admission.admit(_probe("check two")).admitted
    assert probe_check_key(_probe("check one")) != probe_check_key(_probe("check two"))


def test_the_check_runs_again_after_the_minimum_interval() -> None:
    clock = _Clock()
    admission = ProbeAdmission(min_interval_seconds=300, clock=clock)
    assert admission.admit(_probe()).admitted
    clock.now += 299
    assert not admission.admit(_probe()).admitted
    clock.now += 2
    assert admission.admit(_probe()).admitted


def test_a_probe_waits_behind_lane_work() -> None:
    admission = ProbeAdmission(min_interval_seconds=300, clock=_Clock())
    with admission.organic_flight():
        verdict = admission.admit(_probe())
        assert not verdict.admitted
        assert verdict.reason == "organic_work_in_flight"
    # a refusal behind lane work does not spend the interval
    assert admission.admit(_probe()).admitted


def test_organic_requests_are_never_gated() -> None:
    admission = ProbeAdmission(min_interval_seconds=300, clock=_Clock())
    assert all(admission.admit(_organic()).admitted for _ in range(50))


class _Port:
    def __init__(self) -> None:
        self.calls = 0

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        self.calls += 1
        raise RuntimeError("stub run")


@pytest.mark.asyncio
async def test_the_handler_dispatches_one_of_fifty_probes() -> None:
    port = _Port()
    handler = HandlerDelegateSkill(
        dispatch_port=port,
        probe_admission=ProbeAdmission(min_interval_seconds=300, clock=_Clock()),
    )
    results = await asyncio.gather(*(handler.handle(_probe()) for _ in range(50)))
    assert port.calls == 1
    held = [
        r
        for r in results
        if isinstance(r, ModelDelegateSkillFailed)
        and (r.error_message or "").startswith(PROBE_NOT_ADMITTED_PREFIX)
    ]
    assert len(held) == 49
    assert all(r.attempts_count == 0 for r in held)
    assert all(
        r.terminal_failure_cause
        is EnumDelegationTerminalFailureCause.REFUSED_BEFORE_DISPATCH
        for r in held
    )


def _gateway_probe(check_id: str = "C14") -> ModelDelegateSkillRequest:
    """The request shape gateway_checks._task_payload builds: four keys, no provenance (OMN-27805)."""
    return ModelDelegateSkillRequest.model_validate(
        {
            "prompt": (
                f"Reply with exactly the word: alive. Automated {check_id} delegation check."
            ),
            "task_type": "document",
            "source": "external-client",
            "max_tokens": 512,
            "correlation_id": str(uuid4()),
        }
    )


def test_gateway_probe_is_probe() -> None:
    assert _gateway_probe().provenance is None
    assert is_probe(_gateway_probe())
    assert is_probe(_gateway_probe("C30"))
    assert not is_probe(_organic())


def test_gateway_probe_single_flight() -> None:
    admission = ProbeAdmission(min_interval_seconds=300, clock=_Clock())
    first = admission.admit(_gateway_probe())
    second = admission.admit(_gateway_probe())
    assert first.admitted is True
    assert second.admitted is False
    assert second.reason == "check_ran_within_minimum_interval"


@pytest.mark.asyncio
async def test_gateway_probe_behind_lane_work() -> None:
    port = _Port()
    handler = HandlerDelegateSkill(
        dispatch_port=port,
        probe_admission=ProbeAdmission(min_interval_seconds=300, clock=_Clock()),
    )
    admission = handler._probe_admission
    with admission.organic_flight():
        verdict = admission.admit(_gateway_probe())
        assert not verdict.admitted
        assert verdict.reason == "organic_work_in_flight"
    # the lane request is dispatched; the probe never took its slot
    await handler.handle(_organic())
    assert port.calls == 1
    refused = await handler.handle(_gateway_probe())
    ran_again = await handler.handle(_gateway_probe())
    assert port.calls == 2
    assert isinstance(refused, ModelDelegateSkillFailed)
    assert (ran_again.error_message or "").startswith(PROBE_NOT_ADMITTED_PREFIX)
