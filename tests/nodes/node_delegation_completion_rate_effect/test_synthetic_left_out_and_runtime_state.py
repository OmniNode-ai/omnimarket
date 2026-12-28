# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23108 AC5: the day share leaves synthetic runs out, shows how many, and counts a gate-refused run as unfinished.

A run of traffic class synthetic is stored under the experiment data source. A run the runtime ended as refused by the
quality gate can still carry ``terminal_ok`` true, and it is unfinished.
"""

from __future__ import annotations

import pytest

from omnimarket.models.model_delegation_completion_rate import (
    ModelDelegationEventFact,
)
from omnimarket.projection.envelope import DATA_SOURCE_EXPERIMENT
from tests.nodes.node_delegation_completion_rate_compute.completion_rate_support import (
    above_bound_hour,
    event,
)
from tests.nodes.node_delegation_completion_rate_effect.test_day_unfinished_without_reason import (
    run,
)

pytestmark = pytest.mark.unit


def _gate_refused(run_id: str) -> ModelDelegationEventFact:
    return event(120, ok=True, gate=False).model_copy(update={"correlation_id": run_id})


def _planted() -> tuple[ModelDelegationEventFact, ...]:
    return (
        *above_bound_hour(),
        _gate_refused("refused-reads-completed"),
        event(60, ok=False, source=DATA_SOURCE_EXPERIMENT),
        event(120, ok=True, source=DATA_SOURCE_EXPERIMENT),
        event(25 * 60, ok=False, source=DATA_SOURCE_EXPERIMENT),
        event(60, ok=False, source=DATA_SOURCE_EXPERIMENT, shadow=True),
    )


def test_synthetic_left_out_and_runtime_state() -> None:
    result = run(_planted())
    assert result.unfinished_share == pytest.approx(1 / 137)
    assert result.synthetic_left_out == 2
    assert "synthetic_left_out=2 " in result.row
    assert result.failures_without_reason == 0


def test_synthetic_left_out_and_runtime_state_refusal_without_words() -> None:
    silent = _gate_refused("refused-no-words").model_copy(update={"says_why": False})
    result = run((*above_bound_hour(), silent))
    assert result.failures_without_reason_ids == ("refused-no-words",)


def test_synthetic_left_out_and_runtime_state_unjudged_run_stays_finished() -> None:
    unjudged = event(120, ok=True, gate=None)
    result = run((*above_bound_hour(), unjudged))
    assert result.unfinished_share == 0.0
    assert result.synthetic_left_out == 0
