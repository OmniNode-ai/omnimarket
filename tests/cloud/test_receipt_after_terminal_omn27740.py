# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A receipt read throttled after the poll saw a terminal status (OMN-27740).

The C9 walk of 2026-12-16 polled a delegation to ``completed`` and then met a
429 on the receipt read; the command exited with a false quota error. The
receipt read waits that 429 out within the REMAINING delegation budget, and when
the budget is spent the refusal names how many reads were refused and waited
out. The seam is ``httpx.MockTransport``: the real client runs.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError

from omnimarket.cloud.transport_cloud_delegation import CloudDelegationThrottledError
from tests.cloud.test_receipt_throttle_omn27696 import (
    _WORKFLOW_ID,
    _client,
    _FakeClock,
    _receipt_body,
)
from tests.unit.cloud.test_transport_cloud_delegation import _status_body

pytestmark = pytest.mark.unit


def _always_throttled(calls: list[str]) -> Callable[[httpx.Request], httpx.Response]:
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(429, json={"detail": "rate limit exceeded"})

    return handler


def test_receipt_after_terminal_throttled_once_is_waited_out_and_retried() -> None:
    answers = iter(
        [
            httpx.Response(429, json={"detail": "rate limit exceeded"}),
            httpx.Response(200, json=_receipt_body()),
        ]
    )
    clock = _FakeClock()
    receipt = _client(lambda _request: next(answers)).receipt(
        _WORKFLOW_ID,
        runner_identity="my-laptop",
        budget_seconds=120.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
        jitter_fn=lambda: 1.0,
    )

    assert receipt.result_content == "a summary"
    assert len(clock.slept) == 1


def test_receipt_after_terminal_throttled_wait_is_capped_at_30_seconds() -> None:
    answers = iter(
        [httpx.Response(429, json={"detail": "x"}) for _ in range(8)]
        + [httpx.Response(200, json=_receipt_body())]
    )
    clock = _FakeClock()
    _client(lambda _request: next(answers)).receipt(
        _WORKFLOW_ID,
        runner_identity="my-laptop",
        budget_seconds=1000.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
        jitter_fn=lambda: 1.0,
    )

    assert max(clock.slept) == 30.0


def test_receipt_after_terminal_budget_spent_states_the_refused_reads() -> None:
    calls: list[str] = []
    clock = _FakeClock()
    with pytest.raises(CloudDelegationThrottledError) as excinfo:
        _client(_always_throttled(calls)).receipt(
            _WORKFLOW_ID,
            runner_identity="my-laptop",
            budget_seconds=5.0,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            jitter_fn=lambda: 0.0,
        )

    assert excinfo.value.error_code == EnumCoreErrorCode.QUOTA_EXCEEDED
    refused = len(calls)
    waited = len(clock.slept)
    assert refused > 1
    assert f"{refused} receipt reads were refused" in str(excinfo.value)
    assert f"{waited} waited out" in str(excinfo.value)
    assert sum(clock.slept) <= 5.0


def test_receipt_after_terminal_budget_spent_with_none_left_states_one_refusal() -> (
    None
):
    calls: list[str] = []
    with pytest.raises(CloudDelegationThrottledError) as excinfo:
        _client(_always_throttled(calls)).receipt(
            _WORKFLOW_ID, runner_identity="my-laptop", budget_seconds=0.0
        )

    assert "1 receipt reads were refused" in str(excinfo.value)
    assert "0 waited out" in str(excinfo.value)


def test_receipt_after_terminal_budget_is_what_the_poll_left() -> None:
    """With no explicit budget the receipt read draws on the poll's deadline."""
    clock = _FakeClock()
    answers = iter(
        [httpx.Response(200, json=_status_body("completed"))]
        + [httpx.Response(429, json={"detail": "x"}) for _ in range(20)]
    )
    client = _client(lambda _request: next(answers))
    client.poll_until_terminal(
        _WORKFLOW_ID,
        deadline_seconds=40.0,
        sleep_fn=clock.sleep,
        monotonic_fn=clock.monotonic,
        jitter_fn=lambda: 0.0,
    )
    with pytest.raises(CloudDelegationThrottledError):
        client.receipt(
            _WORKFLOW_ID,
            runner_identity="my-laptop",
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            jitter_fn=lambda: 0.0,
        )

    assert sum(clock.slept) <= 40.0


def test_a_429_on_submit_is_surfaced_immediately_while_the_receipt_wait_is_counted() -> (
    None
):
    """Submit is never retried; the receipt wait that follows it states its count."""
    submits: list[str] = []

    def refuse_submit(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/workflows/contracts":
            return httpx.Response(404, json={"detail": "Not Found"})
        submits.append(request.url.path)
        return httpx.Response(429, json={"detail": "plan quota exhausted"})

    with pytest.raises(ModelOnexError) as submit_excinfo:
        _client(refuse_submit).submit(
            prompt="p", task_type="summarization", max_tokens=None
        )
    receipt_calls: list[str] = []
    clock = _FakeClock()
    with pytest.raises(CloudDelegationThrottledError) as receipt_excinfo:
        _client(_always_throttled(receipt_calls)).receipt(
            _WORKFLOW_ID,
            runner_identity="my-laptop",
            budget_seconds=5.0,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
            jitter_fn=lambda: 0.0,
        )

    assert submit_excinfo.value.error_code == EnumCoreErrorCode.QUOTA_EXCEEDED
    assert len(submits) == 1
    assert f"{len(receipt_calls)} receipt reads were refused" in str(
        receipt_excinfo.value
    )
