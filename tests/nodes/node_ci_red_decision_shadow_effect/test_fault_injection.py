# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC2: an endpoint refusal, timeout or error is decider=refused and never raises."""

from collections.abc import Callable
from typing import Any

import httpx
import pytest

from omnimarket.models.ci_red_shadow import EnumCiRedShadowDecider
from tests.nodes.node_ci_red_decision_shadow_effect.conftest import (
    ADAPTER_SHA,
    StubStore,
    StubUnit,
    handler_for,
    request_model,
)

pytestmark = pytest.mark.unit


def raising(error: BaseException) -> Callable[[httpx.Request], httpx.Response]:
    def respond(_request: httpx.Request) -> httpx.Response:
        raise error

    return respond


def body(**changes: Any) -> Callable[[httpx.Request], httpx.Response]:
    payload: dict[str, Any] = {
        "adapter_sha": ADAPTER_SHA,
        "probabilities": {
            "shared_cause": 0.2,
            "flaky_or_base": 0.3,
            "real_failure": 0.5,
        },
    }
    payload.update(changes)
    return lambda _request: httpx.Response(200, json=payload)


@pytest.mark.parametrize(
    ("respond", "reason"),
    [
        (raising(httpx.ConnectError("refused")), "unit_unreachable"),
        (raising(httpx.ReadTimeout("slow")), "unit_timed_out"),
        (raising(httpx.ConnectTimeout("slow")), "unit_timed_out"),
        (lambda _r: httpx.Response(503), "unit_error"),
        (lambda _r: httpx.Response(302, headers={"location": "/x"}), "unit_error"),
        (raising(RuntimeError("boom")), "unexpected_error"),
        (lambda _r: httpx.Response(200, content=b"not json"), "invalid_response"),
        (lambda _r: httpx.Response(200, json=[1]), "invalid_response"),
        (body(probabilities={"real_failure": 1.0}), "invalid_response"),
        (
            body(
                probabilities={
                    "shared_cause": 0.9,
                    "flaky_or_base": 0.9,
                    "real_failure": 0.9,
                }
            ),
            "invalid_response",
        ),
        (
            body(
                probabilities={
                    "shared_cause": -0.5,
                    "flaky_or_base": 0.5,
                    "real_failure": 1.0,
                }
            ),
            "invalid_response",
        ),
        (body(adapter_sha="c" * 64), "adapter_mismatch"),
    ],
)
def test_a_failed_call_is_a_refused_record(
    store: StubStore,
    respond: Callable[[httpx.Request], httpx.Response],
    reason: str,
) -> None:
    unit = StubUnit(respond)

    record = handler_for(unit.transport, store).handle(request_model())

    assert record.decider is EnumCiRedShadowDecider.REFUSED
    assert record.refusal_reason == reason
    assert record.predicted_class is None
    assert record.probabilities == {}
    assert record.confident is False
    assert record.threshold == 0.8
    assert record.adapter_sha == ADAPTER_SHA
    assert record.latency_ms is not None
    assert len(unit.seen) == 1
