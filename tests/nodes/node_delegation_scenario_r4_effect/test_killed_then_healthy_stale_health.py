# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Scenario R4 leg killed_then_healthy after a recorded red run (OMN-27706).

STATUS 2026-12-16T19:17:06Z (conclusion=failure) read -killed_then_healthy_completed (status failed, cause
returned_to_caller), -killed_then_healthy_healthy_accepted and -killed_then_healthy_answer_bytes, while
+killed_then_healthy_walked_both and +killed_then_healthy_typed held. Both rungs were walked and the killed rung was typed,
yet the healthy rung was not accepted: the delegation effect caches a failed /health probe per endpoint url for 60 s, and
a loopback port is reused. A rung stopped in an earlier leg (its free port closed) left ``False`` under a url a later healthy
stub then bound, so the healthy rung was skipped as unhealthy.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from omnimarket.handlers.delegation_readiness_probe import (
    LoopbackStubServers,
    ModelLegSpec,
    ProtocolLegTransport,
    run_leg,
)
from omnimarket.nodes.node_delegation_scenario_r4_effect.handlers.handler_scenario_r4 import (
    NODE_DIR,
    load_inputs,
    load_runtime,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_llm_delegation_call as effect_mod,
)

pytestmark = pytest.mark.unit

RECORDED_ROW_B_FAILED = (
    "-killed_then_healthy_completed",
    "-killed_then_healthy_healthy_accepted",
    "-killed_then_healthy_answer_bytes",
)
RUNTIME = load_runtime()
INPUTS = load_inputs(NODE_DIR / RUNTIME.inputs_relpath)


class _PoisonedHealthyUrl(LoopbackStubServers):
    """Loopback stubs where the healthy rung's url holds a fresh unhealthy verdict, as a port a stopped rung used does."""

    def endpoints(self, leg: ModelLegSpec) -> dict[str, str]:
        urls = super().endpoints(leg)
        effect_mod._health_cache[urls[leg.rungs[-1].backend_id]] = (
            time.monotonic(),
            False,
        )
        return urls


def _leg() -> ModelLegSpec:
    leg = next(x for x in INPUTS.recover_legs if x.name == "killed_then_healthy")
    return INPUTS.leg_spec(leg.name, leg.rungs)


def test_killed_then_healthy_healthy_rung_accepted_despite_stale_unhealthy_verdict(
    tmp_path: Path,
) -> None:
    transport: ProtocolLegTransport = _PoisonedHealthyUrl()
    try:
        outcome = run_leg(
            _leg(),
            transport,
            work_dir=tmp_path,
            tenant_slug=RUNTIME.probe_tenant_slug,
        )
    finally:
        transport.close()
    assert outcome.status == "completed", (
        RECORDED_ROW_B_FAILED,
        outcome.terminal_failure_cause,
    )
    assert outcome.walked == ("r4-killed", "r4-healthy")
    assert outcome.attempts[-1].accepted
    assert INPUTS.answer_marker in outcome.final_answer
