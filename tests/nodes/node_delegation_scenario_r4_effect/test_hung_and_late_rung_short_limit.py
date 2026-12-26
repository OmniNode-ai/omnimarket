# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A hung rung and a late rung are followed by the healthy one inside a short request limit (OMN-27203).

A live local rung declares a 300 s ``timeout_ms``. A caller who names a limit too short for two 45 s rung floors used to
get no reserve at all: the first rung took the whole limit, and the healthy rung was skipped as under the floor, so the run
ended ``timeout`` with no rung that could answer ever asked.

Both shapes run the R4 leg runner over loopback stubs called by the real delegation effect; no model server is involved.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.handlers.delegation_readiness_probe import (
    LegTransportScope,
    LoopbackStubServers,
    ModelLegOutcome,
    ModelRungScript,
    run_leg,
)
from omnimarket.nodes.node_delegation_scenario_r4_effect.handlers.handler_scenario_r4 import (
    NODE_DIR,
    load_inputs,
    load_runtime,
)

pytestmark = pytest.mark.unit

#: Under two rung floors (45 s each) for the ``research`` class, so the class floor alone reserves nothing.
_REQUEST_LIMIT_SECONDS = 30
#: What the live local rungs declare: longer than any limit this test names.
_LIVE_RUNG_TIMEOUT_MS = 300_000


def _run(tmp_path: Path, name: str, *, delay_ms: int) -> ModelLegOutcome:
    runtime = load_runtime()
    inputs = load_inputs(NODE_DIR / runtime.inputs_relpath)
    spec = inputs.leg_spec(
        name,
        (
            ModelRungScript(
                backend_id="r4-bad",
                model_id="stub-bad",
                behaviour="slow",
                delay_ms=delay_ms,
                timeout_ms=_LIVE_RUNG_TIMEOUT_MS,
            ),
            ModelRungScript(
                backend_id="r4-healthy",
                model_id="stub-healthy",
                behaviour="answer",
                timeout_ms=_LIVE_RUNG_TIMEOUT_MS,
            ),
        ),
    ).model_copy(update={"requested_timeout_seconds": _REQUEST_LIMIT_SECONDS})
    with LegTransportScope(LoopbackStubServers(runtime.loopback_host)) as transport:
        return run_leg(
            spec,
            transport,
            work_dir=tmp_path,
            tenant_slug=runtime.probe_tenant_slug,
        )


@pytest.mark.parametrize(
    ("name", "delay_ms"),
    [
        # Accepts the call and never answers while the run lives.
        ("hung_then_healthy", 600_000),
        # Would answer, but only after the request limit is over.
        ("late_then_healthy", (_REQUEST_LIMIT_SECONDS + 5) * 1000),
    ],
)
def test_a_bad_first_rung_is_followed_by_the_healthy_rung_inside_the_request_limit(
    tmp_path: Path, name: str, delay_ms: int
) -> None:
    outcome = _run(tmp_path, name, delay_ms=delay_ms)

    assert outcome.status == "completed", outcome
    assert outcome.walked == ("r4-bad", "r4-healthy"), outcome
    assert outcome.attempts[0].failure_class == "timeout", outcome
    assert outcome.attempts[-1].accepted, outcome
    assert "R4-FIXED-ANSWER-7f3a" in outcome.final_answer
    assert outcome.execution_duration_ms <= _REQUEST_LIMIT_SECONDS * 1000, outcome
