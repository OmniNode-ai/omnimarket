# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A point query never queues behind a window read, and the node reports a stuck consumer (OMN-26609).

The incident: one consumer worked every query in order, so a holds read (a point query) waited
behind window reads of up to 20000 rows. With 10 to 35 window reads a minute the push guard's holds
read took 16 to 120 s and timed out. The fix gives point queries their own topic and their own
serial lane, declared in the contract, and gives the node a health item that reports a detached
consumer or a backlog over a declared bound.
"""

from __future__ import annotations

import threading
import time
from datetime import timedelta
from pathlib import Path
from queue import Queue
from typing import NamedTuple

import pytest
import yaml

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.handler_work_ledger_query import (
    HandlerWorkLedgerQuery,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_health import (
    EnumQueryHealthStatus,
    evaluate_query_health,
    load_query_health_bounds,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_lanes import (
    command_topic_for,
    load_query_lanes,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import (
    FakeStateReader,
    claim_entity,
    hold_entity,
    node,
    request,
)

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)
WINDOW_READ_S = 0.4
POINT_BOUND_S = 0.3


def test_every_point_kind_has_a_lane_other_than_the_window_lane() -> None:
    lanes = load_query_lanes(CONTRACT)
    for kind in (
        EnumWorkLedgerQueryKind.HOLDS,
        EnumWorkLedgerQueryKind.OPEN_CLAIMS,
        EnumWorkLedgerQueryKind.INBOX,
        EnumWorkLedgerQueryKind.OPEN_RULINGS,
    ):
        assert command_topic_for(kind, lanes) == lanes.point_topic
    assert command_topic_for(EnumWorkLedgerQueryKind.ROWS, lanes) == lanes.window_topic
    assert lanes.point_topic != lanes.window_topic


def test_the_contract_subscribes_and_routes_both_lanes() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    lanes = load_query_lanes(CONTRACT)
    assert set(contract["event_bus"]["subscribe_topics"]) >= {
        lanes.point_topic,
        lanes.window_topic,
    }
    routed = {h["topic"] for h in contract["handler_routing"]["handlers"]}
    assert {lanes.point_topic, lanes.window_topic} <= routed


class _Job(NamedTuple):
    req: ModelWorkLedgerQueryRequest
    sent: float


def _serve(
    inbox: Queue[_Job | None],
    done: dict[int, float],
    handler: HandlerWorkLedgerQuery,
) -> None:
    """One lane's consumer: strictly one request at a time, as the runtime serves a topic."""
    while True:
        item = inbox.get()
        if item is None:
            return
        req, sent = item
        if req.query is EnumWorkLedgerQueryKind.ROWS:
            time.sleep(WINDOW_READ_S)  # a window read of thousands of rows
        else:
            handler.handle(req)
        done[id(req)] = time.monotonic() - sent


def _run(*, split: bool) -> float:
    lanes = load_query_lanes(CONTRACT)
    topic_queues: dict[str, Queue[_Job | None]] = {}
    done: dict[int, float] = {}
    threads = []
    handler = node(FakeStateReader((claim_entity(), hold_entity())))
    handler.handle(request(EnumWorkLedgerQueryKind.HOLDS))  # warm the contract load
    for topic in {lanes.point_topic, lanes.window_topic}:
        topic_queues[topic] = Queue()
        t = threading.Thread(target=_serve, args=(topic_queues[topic], done, handler))
        t.start()
        threads.append(t)

    def publish(kind: EnumWorkLedgerQueryKind) -> ModelWorkLedgerQueryRequest:
        req = request(kind)
        topic = command_topic_for(kind, lanes) if split else lanes.window_topic
        topic_queues[topic].put(_Job(req, time.monotonic()))
        return req

    for _ in range(5):
        publish(EnumWorkLedgerQueryKind.ROWS)
    holds = publish(EnumWorkLedgerQueryKind.HOLDS)
    for q in topic_queues.values():
        q.put(None)
    for t in threads:
        t.join()
    return done[id(holds)]


def test_a_holds_query_behind_five_window_reads_is_answered_within_its_bound() -> None:
    assert _run(split=True) < POINT_BOUND_S


def test_control_one_shared_lane_queues_the_holds_query_behind_the_window_reads() -> (
    None
):
    assert _run(split=False) > 5 * WINDOW_READ_S


def test_health_reports_detached_consumer_instead_of_healthy() -> None:
    bounds = load_query_health_bounds(CONTRACT)
    health = evaluate_query_health(
        assigned_partitions={"point": 0, "window": 1},
        lag={"point": 0, "window": 0},
        oldest_pending_age=timedelta(0),
        bounds=bounds,
    )
    assert health.status is EnumQueryHealthStatus.DETACHED
    assert "point" in health.detail


def test_health_reports_backlog_over_the_declared_bound() -> None:
    bounds = load_query_health_bounds(CONTRACT)
    health = evaluate_query_health(
        assigned_partitions={"point": 1, "window": 1},
        lag={"point": 0, "window": bounds.max_lag + 1},
        oldest_pending_age=timedelta(seconds=1),
        bounds=bounds,
    )
    assert health.status is EnumQueryHealthStatus.BACKLOGGED
    assert "window" in health.detail


def test_health_reports_old_pending_request_as_backlog() -> None:
    bounds = load_query_health_bounds(CONTRACT)
    health = evaluate_query_health(
        assigned_partitions={"point": 1, "window": 1},
        lag={"point": 1, "window": 0},
        oldest_pending_age=timedelta(seconds=bounds.max_pending_age_seconds + 1),
        bounds=bounds,
    )
    assert health.status is EnumQueryHealthStatus.BACKLOGGED


def test_health_is_healthy_only_when_attached_and_within_bounds() -> None:
    bounds = load_query_health_bounds(CONTRACT)
    health = evaluate_query_health(
        assigned_partitions={"point": 1, "window": 1},
        lag={"point": 0, "window": 2},
        oldest_pending_age=timedelta(seconds=1),
        bounds=bounds,
    )
    assert health.status is EnumQueryHealthStatus.HEALTHY


def test_health_with_an_unreadable_lane_is_not_healthy() -> None:
    bounds = load_query_health_bounds(CONTRACT)
    health = evaluate_query_health(
        assigned_partitions={"point": 1},
        lag={"point": 0},
        oldest_pending_age=timedelta(0),
        bounds=bounds,
    )
    assert health.status is not EnumQueryHealthStatus.HEALTHY
