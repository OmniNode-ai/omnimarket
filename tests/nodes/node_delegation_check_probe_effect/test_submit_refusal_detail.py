# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused submit names the gateway's body and Retry-After in the failed clause, not only the status (OMN-26856).

Six of ten hourly probe runs read ``the run reads None (submit answered 429)`` and the 429 body was discarded, so the emitter
could not be named from the probe's own evidence.
"""

from __future__ import annotations

from typing import Any

import pytest
from _gateway_fake import FakeClock, FakeGateway

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.gateway_checks import (
    GatewayRunSettings,
    run_gateway_check,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_gateway_check import (
    ModelGatewayObservation,
)

SETTINGS = GatewayRunSettings(run_budget_s=5.0, poll_interval_s=0.0)


def _refuse(
    method: str, path: str, auth: str, body: Any
) -> ModelGatewayObservation | None:
    if method == "POST" and path == "/v1/workflows":
        return ModelGatewayObservation(
            status=429,
            body={
                "code": "rate_limit.tenant",
                "detail": "tenant dev-check-keyless over its window",
            },
            retry_after="37",
        )
    return None


@pytest.mark.unit
def test_a_429_submit_clause_names_the_body_and_retry_after() -> None:
    gateway = FakeGateway()
    gateway.override = _refuse
    clock = FakeClock()
    reading = run_gateway_check(
        "C29", gateway, SETTINGS, sleep=clock.sleep, monotonic=clock.monotonic
    )
    failed = {c.name: c for c in reading.clauses if not c.ok}
    detail = failed["completed_under_tenant_key"].detail
    assert "submit answered 429" in detail
    assert "rate_limit.tenant" in detail
    assert "dev-check-keyless over its window" in detail
    assert "Retry-After 37" in detail


@pytest.mark.unit
def test_an_accepted_submit_detail_is_unchanged() -> None:
    clock = FakeClock()
    reading = run_gateway_check(
        "C29", FakeGateway(), SETTINGS, sleep=clock.sleep, monotonic=clock.monotonic
    )
    assert all("Retry-After" not in c.detail for c in reading.clauses)
