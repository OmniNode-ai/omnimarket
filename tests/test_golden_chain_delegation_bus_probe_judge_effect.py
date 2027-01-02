# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of node_delegation_bus_probe_judge_effect: a probe terminal in, a board probe result out."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.delegation_bus_probe import encode_probe_correlation_id
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.handlers.handler_delegation_bus_probe_judge import (
    HandlerDelegationBusProbeJudge,
)
from omnimarket.nodes.node_delegation_bus_probe_judge_effect.models import (
    ModelDelegationBusProbeTerminal,
)

pytestmark = pytest.mark.unit


def test_known_good_passes_and_known_bad_fails() -> None:
    cid = str(encode_probe_correlation_id(datetime(2026, 12, 9, 22, 30, tzinfo=UTC)))
    judge = HandlerDelegationBusProbeJudge()

    def terminal(topic: str, content: str) -> ModelDelegationBusProbeTerminal:
        return ModelDelegationBusProbeTerminal.model_validate(
            {
                "_topic": topic,
                "correlation_id": cid,
                "content": content,
                "quality_passed": True,
                "latency_ms": 1000,
                "cumulative_attempt_cost": 0.0,
            }
        )

    good = judge.handle(
        terminal("onex.evt.omnibase-infra.delegation-completed.v1", "pong")
    )
    bad = judge.handle(
        terminal("onex.evt.omnibase-infra.delegation-completed.v1", "nope")
    )
    assert good is not None
    assert good.outcome == "PASS"
    assert bad is not None
    assert bad.outcome == "FAIL"
