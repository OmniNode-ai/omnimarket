# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The receipt fetch backs off on a 429 the way the status poll does (OMN-27696).

``cloud delegate`` and ``cloud receipt`` both fetch the receipt through
``TransportCloudDelegation.receipt``. Before this change that one GET raised on
a 429, so a walk that had already submitted and polled to ``completed`` failed
on the last call. The seam is ``httpx.MockTransport``: the real client runs.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable

import httpx
import pytest
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from pydantic import SecretStr

from omnimarket.cloud.transport_cloud_delegation import (
    CLOUD_DELEGATION_WORKFLOW_TYPE,
    CloudDelegationThrottledError,
    TransportCloudDelegation,
)

pytestmark = pytest.mark.unit

_WORKFLOW_ID = "88ceab3f-37b3-4125-bc67-4c46a19eee5b"


def _receipt_body() -> dict[str, object]:
    return {
        "workflow_id": _WORKFLOW_ID,
        "tenant_id": str(uuid.uuid4()),
        "correlation_id": str(uuid.uuid4()),
        "workflow_type": CLOUD_DELEGATION_WORKFLOW_TYPE,
        "status": "completed",
        "submitted_at": "2026-08-29T15:00:00Z",
        "completed_at": "2026-08-29T15:00:08Z",
        "terminal_model_used": "gemini-2.5-flash-lite",
        "terminal_total_tokens": 99,
        "terminal_latency_ms": 1083,
        "route": None,
        "provider": None,
        "result_content": "a summary",
        "event_count": 4,
        "projection_row_hash": "31266a6d",
        "terminal_event_hash": "9fe84da7",
        "verifier": "my-laptop",
    }


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> TransportCloudDelegation:
    return TransportCloudDelegation(
        base_url="https://dev.api.omninode.ai",
        api_key=SecretStr("onxk_testkey"),
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )


def test_receipt_throttle_twice_then_200_returns_the_receipt() -> None:
    answers = iter(
        [
            httpx.Response(429, json={"detail": "rate limit exceeded"}),
            httpx.Response(429, json={"detail": "rate limit exceeded"}),
            httpx.Response(200, json=_receipt_body()),
        ]
    )
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return next(answers)

    clock = _FakeClock()
    receipt = _client(handler).receipt(
        _WORKFLOW_ID,
        runner_identity="my-laptop",
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
        jitter_fn=lambda: 0.0,
    )

    assert receipt.result_content == "a summary"
    assert len(calls) == 3
    # The poll loop's schedule: 3 s base doubling, times the 0.5 jitter floor.
    assert clock.slept == [1.5, 3.0]


def test_receipt_throttle_obeys_retry_after() -> None:
    answers = iter(
        [
            httpx.Response(429, headers={"retry-after": "7"}, json={"detail": "x"}),
            httpx.Response(200, json=_receipt_body()),
        ]
    )
    clock = _FakeClock()
    _client(lambda _request: next(answers)).receipt(
        _WORKFLOW_ID,
        runner_identity="my-laptop",
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
    )

    assert clock.slept == [7.0]


def test_receipt_throttle_past_the_budget_raises_naming_the_receipt_fetch() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(429, json={"detail": "rate limit exceeded"})

    clock = _FakeClock()
    with pytest.raises(CloudDelegationThrottledError) as excinfo:
        _client(handler).receipt(
            _WORKFLOW_ID,
            runner_identity="my-laptop",
            budget_seconds=5.0,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            jitter_fn=lambda: 0.0,
        )

    assert excinfo.value.error_code == EnumCoreErrorCode.QUOTA_EXCEEDED
    assert "fetch the delegation receipt" in str(excinfo.value)
    # Waited, but never past the budget it was given.
    assert sum(clock.slept) <= 5.0
    assert len(calls) > 1
