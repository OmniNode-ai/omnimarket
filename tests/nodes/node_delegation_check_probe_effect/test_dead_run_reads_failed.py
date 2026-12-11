# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""C16 and C28 read a dead or invalid run as failed, never as published (OMN-27115).

A run the gateway accepted and never settled sits at ``published``. The two checks that submit a deliberately dying run must
grade that run red and say so in the clause: a run that stays ``published`` is a dead run, not one still running.
"""

from __future__ import annotations

from typing import Any

import pytest
from _gateway_fake import FakeClock, FakeGateway

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.gateway_checks import (
    GatewayRunSettings,
    run_gateway_check,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    CheckId,
    EnumCheckVerdict,
    ModelDelegationCheckReading,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_gateway_check import (
    ModelGatewayObservation,
)

pytestmark = pytest.mark.unit

DEAD_CLAUSE = {"C16": "dead_run_typed_failure", "C28": "invalid_payload_observed"}


def _published_when_dying(
    check: CheckId, body_of: Any = None
) -> tuple[FakeGateway, ModelDelegationCheckReading]:
    gateway = FakeGateway()

    def stuck(m: str, p: str, a: str, b: Any) -> ModelGatewayObservation | None:
        if (
            "/status" in p
            and gateway._runs
            and list(gateway._runs.values())[-1]["dying"]
        ):
            return ModelGatewayObservation(
                status=200,
                body=body_of or {"status": "published"},
            )
        return None

    gateway.override = stuck
    clock = FakeClock()
    reading = run_gateway_check(
        check,
        gateway,
        GatewayRunSettings(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    return gateway, reading


@pytest.mark.parametrize("check", ["C16", "C28"])
def test_dead_run_reads_failed_when_the_gateway_leaves_it_published(
    check: CheckId,
) -> None:
    _, reading = _published_when_dying(check)
    assert reading.verdict() is EnumCheckVerdict.FAIL
    clause = next(c for c in reading.clauses if c.name == DEAD_CLAUSE[check])
    assert not clause.ok
    assert "published" in clause.detail
    assert "never reached a terminal state" in clause.detail
    assert "dead run reads failed" in clause.detail


@pytest.mark.parametrize("check", ["C16", "C28"])
def test_dead_run_reads_failed_when_the_status_answer_has_no_state(
    check: CheckId,
) -> None:
    _, reading = _published_when_dying(check, body_of={"workflow_id": "x"})
    clause = next(c for c in reading.clauses if c.name == DEAD_CLAUSE[check])
    assert not clause.ok
    assert "never reached a terminal state" in clause.detail


@pytest.mark.parametrize("check", ["C16", "C28"])
def test_dead_run_reads_failed_positive_control_a_failed_run_passes_the_clause(
    check: CheckId,
) -> None:
    gateway = FakeGateway()
    clock = FakeClock()
    reading = run_gateway_check(
        check,
        gateway,
        GatewayRunSettings(),
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )
    clause = next(c for c in reading.clauses if c.name == DEAD_CLAUSE[check])
    assert clause.ok
