# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The query node's health reads unhealthy while the service is full (OMN-24239).

One caller's long reads held every worker, requests behind them waited past their time limit, and
the node's health still read healthy: nothing told it how busy its workers were. The runtime handler
takes every request, so it holds that reading.
"""

from __future__ import annotations

import contextlib
import logging
import threading
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import cast

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerStatePage,
    ModelWorkLedgerStateQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query_expiry import (
    HandlerWorkLedgerQueryExpiry,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_health import (
    EnumQueryHealthStatus,
    forget_member_worker_loads,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_reader import (
    ProtocolWorkLedgerQueryReader,
    load_reader_concurrency,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    NOW,
    FakeStateReader,
    claim_entity,
    request,
)
from tests.unit.nodes.node_work_ledger_query_effect.test_point_query_lane_omn26609 import (
    CONTRACT,
)

pytestmark = pytest.mark.unit

WORKERS = load_reader_concurrency(CONTRACT).max_in_flight_records
PAST_BOUND = timedelta(seconds=31)
JOIN_S = 10.0


@pytest.fixture(autouse=True)
def _fresh_process_load() -> None:
    forget_member_worker_loads()


class Clock:
    def __init__(self) -> None:
        self.at = NOW

    def __call__(self) -> datetime:
        return self.at


class HeldReader(FakeStateReader):
    """A state reader whose reads stay in flight until the test releases them."""

    def __init__(self) -> None:
        super().__init__((claim_entity(),))
        self.release = threading.Event()
        self.started = threading.Semaphore(0)
        self.hold = True

    def read_state_page(
        self, *, query: ModelWorkLedgerStateQuery
    ) -> ModelWorkLedgerStatePage:
        if self.hold:
            self.started.release()
            assert self.release.wait(JOIN_S)
        return super().read_state_page(query=query)


def _service() -> tuple[HandlerWorkLedgerQueryExpiry, HeldReader, Clock]:
    clock, reader = Clock(), HeldReader()
    handler = HandlerWorkLedgerQueryExpiry(
        reader=cast(ProtocolWorkLedgerQueryReader, reader),
        now=clock,
    )
    return handler, reader, clock


@contextlib.contextmanager
def _busy(
    handler: HandlerWorkLedgerQueryExpiry, reader: HeldReader, count: int
) -> Iterator[None]:
    threads = [
        threading.Thread(
            target=handler.handle, args=(request(EnumWorkLedgerQueryKind.HOLDS),)
        )
        for _ in range(count)
    ]
    for thread in threads:
        thread.start()
    try:
        for _ in range(count):
            assert reader.started.acquire(timeout=JOIN_S)
        yield
    finally:
        reader.release.set()
        for thread in threads:
            thread.join(JOIN_S)


def _take_late_request(handler: HandlerWorkLedgerQueryExpiry, **fields: object) -> None:
    """A request whose caller's time limit passed while it waited to be taken."""
    handler.handle(request(EnumWorkLedgerQueryKind.HOLDS, **fields))


EXPIRED_BY_AGE = {"requested_at": NOW - timedelta(seconds=700), "max_age_seconds": 600}
EXPIRED_BY_DEADLINE = {"deadline": NOW - timedelta(seconds=1)}

_HEALTH_PREFIX = "ledger-query health status="


def _health_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.getMessage().startswith(_HEALTH_PREFIX)
    ]


def test_an_idle_service_reads_healthy() -> None:
    handler, _, _ = _service()
    assert handler.health().status is EnumQueryHealthStatus.HEALTHY


def test_a_full_service_whose_requests_wait_past_the_bound_reads_unhealthy() -> None:
    handler, reader, clock = _service()
    with _busy(handler, reader, WORKERS):
        clock.at = NOW + PAST_BOUND
        health = handler.health()
    assert health.status is EnumQueryHealthStatus.BACKLOGGED
    assert f"all {WORKERS} workers busy" in health.detail


@pytest.mark.parametrize("late", [EXPIRED_BY_AGE, EXPIRED_BY_DEADLINE])
def test_a_full_service_taking_a_request_past_its_limit_reads_unhealthy(
    late: dict[str, object],
) -> None:
    handler, reader, _ = _service()
    with _busy(handler, reader, WORKERS - 1):
        reader.hold = False
        _take_late_request(handler, **late)
        reader.hold = True
        with _busy(handler, reader, 1):
            health = handler.health()
    assert health.status is EnumQueryHealthStatus.BACKLOGGED
    assert "past its time limit" in health.detail


def test_a_briefly_full_service_with_no_late_request_reads_healthy() -> None:
    handler, reader, _ = _service()
    with _busy(handler, reader, WORKERS):
        assert handler.health().status is EnumQueryHealthStatus.HEALTHY


def test_a_free_worker_reads_healthy_however_long_the_others_run() -> None:
    handler, reader, clock = _service()
    with _busy(handler, reader, WORKERS - 1):
        clock.at = NOW + PAST_BOUND
        assert handler.health().status is EnumQueryHealthStatus.HEALTHY


def test_a_late_request_on_an_idle_service_reads_healthy() -> None:
    """A backlog taken after a restart is late, but no worker is busy."""
    handler, _, _ = _service()
    _take_late_request(handler, **EXPIRED_BY_AGE)
    assert handler.health().status is EnumQueryHealthStatus.HEALTHY


@pytest.mark.parametrize("late", [EXPIRED_BY_AGE, EXPIRED_BY_DEADLINE])
def test_a_late_request_on_a_full_service_logs_a_health_warning(
    late: dict[str, object], caplog: pytest.LogCaptureFixture
) -> None:
    handler, reader, _ = _service()
    with (
        caplog.at_level(
            logging.WARNING, logger="omnimarket.nodes.node_work_ledger_query_effect"
        ),
        _busy(handler, reader, WORKERS - 1),
    ):
        reader.hold = False
        try:
            _take_late_request(handler, **late)
        finally:
            reader.hold = True
    warnings = _health_warnings(caplog)
    assert warnings
    assert any("past its time limit" in message for message in warnings)


def test_a_full_service_past_the_bound_logs_a_health_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler, reader, clock = _service()
    with (
        caplog.at_level(
            logging.WARNING, logger="omnimarket.nodes.node_work_ledger_query_effect"
        ),
        _busy(handler, reader, WORKERS),
    ):
        clock.at = NOW + PAST_BOUND
    warnings = _health_warnings(caplog)
    assert warnings
    assert any(f"all {WORKERS} workers busy" in message for message in warnings)


def test_a_late_request_on_an_idle_service_logs_no_health_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    handler, _, _ = _service()
    with caplog.at_level(
        logging.WARNING, logger="omnimarket.nodes.node_work_ledger_query_effect"
    ):
        _take_late_request(handler, **EXPIRED_BY_AGE)
    assert _health_warnings(caplog) == []


def test_health_recovers_once_the_workers_free_up() -> None:
    handler, reader, clock = _service()
    with _busy(handler, reader, WORKERS):
        clock.at = NOW + PAST_BOUND
    assert handler.health().status is EnumQueryHealthStatus.HEALTHY


def test_the_workers_of_both_routes_count_as_one_service() -> None:
    """The runtime builds a handler per route; each alone never holds every worker."""
    point, point_reader, clock = _service()
    window, window_reader, window_clock = _service()
    with _busy(point, point_reader, WORKERS - 1), _busy(window, window_reader, 1):
        clock.at = window_clock.at = NOW + PAST_BOUND
        assert window.health().status is EnumQueryHealthStatus.BACKLOGGED
