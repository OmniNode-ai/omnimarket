# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared bound holds when a status poll stalls or fails (OMN-18296).

``httpx.MockTransport`` stands in for the socket. A stalled poll advances the
test's clock by whatever read timeout the request actually carried, which is
what a real socket would spend before giving up.
"""

from __future__ import annotations

from collections.abc import Callable

import httpx
import pytest
from omnibase_core.enums.enum_core_error_code import EnumCoreErrorCode
from omnibase_core.errors.model_onex_error import ModelOnexError
from pydantic import SecretStr

from omnimarket.cloud.transport_cloud_delegation import TransportCloudDelegation

pytestmark = pytest.mark.unit

_WORKFLOW_ID = "88ceab3f-37b3-4125-bc67-4c46a19eee5b"
_BOUND = 900.0


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _published() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "workflow_id": _WORKFLOW_ID,
            "workflow_type": "delegation-inference",
            "status": "published",
            "envelope_id": _WORKFLOW_ID,
            "correlation_id": _WORKFLOW_ID,
            "command_topic": "topic",
            "submitted_at": "2026-08-29T15:00:00Z",
            "updated_at": "2026-08-29T15:00:08Z",
        },
    )


def _poll(
    handler: Callable[[httpx.Request], httpx.Response],
    clock: _Clock,
    *,
    request_timeout: float = _BOUND,
) -> ModelOnexError:
    client = TransportCloudDelegation(
        base_url="https://gateway.invalid",
        api_key=SecretStr("onxk_testkey"),
        timeout_seconds=request_timeout,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    with pytest.raises(ModelOnexError) as excinfo:
        client.poll_until_terminal(
            _WORKFLOW_ID,
            deadline_seconds=_BOUND,
            sleep_fn=clock.sleep,
            monotonic_fn=clock.monotonic,
        )
    return excinfo.value


def test_a_status_request_that_stalls_is_cut_off_at_the_bound() -> None:
    clock = _Clock()
    started: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        started.append(clock.now)
        if len(started) < 3:
            return _published()
        clock.now += min(899.0, request.extensions["timeout"]["read"])
        raise httpx.ReadTimeout("stalled", request=request)

    error = _poll(handler, clock)

    assert clock.now == pytest.approx(_BOUND)
    assert len(started) == 3
    assert error.error_code == EnumCoreErrorCode.TIMEOUT_EXCEEDED
    assert "900s bound" in str(error)
    assert "ReadTimeout" in str(error)


def test_a_request_keeps_the_shorter_of_its_own_timeout_and_the_time_left() -> None:
    clock = _Clock()
    seen: list[tuple[float, float]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.extensions["timeout"]["read"], _BOUND - clock.now))
        return _published()

    _poll(handler, clock, request_timeout=30.0)

    assert all(timeout == pytest.approx(min(30.0, left)) for timeout, left in seen)
    assert all(left > 0.0 for _, left in seen), "no poll starts at or past the bound"
    assert seen[-1][0] < 30.0


def _answers_503(request: httpx.Request) -> httpx.Response:
    return httpx.Response(503, json={"detail": "upstream down"})


def _refuses_the_connection(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    ("third_poll", "error_code", "failure"),
    [
        (_answers_503, EnumCoreErrorCode.SERVICE_UNAVAILABLE, "503"),
        (_refuses_the_connection, EnumCoreErrorCode.NETWORK_ERROR, "ConnectError"),
    ],
)
def test_a_failed_poll_names_the_bound_and_the_failure(
    third_poll: Callable[[httpx.Request], httpx.Response],
    error_code: EnumCoreErrorCode,
    failure: str,
) -> None:
    clock = _Clock()
    polls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        polls.append(clock.now)
        return _published() if len(polls) < 3 else third_poll(request)

    error = _poll(handler, clock)

    assert len(polls) == 3
    assert error.error_code == error_code
    assert "900s bound" in str(error)
    assert failure in str(error)
    assert _WORKFLOW_ID in str(error)
    assert "'published'" in str(error)
