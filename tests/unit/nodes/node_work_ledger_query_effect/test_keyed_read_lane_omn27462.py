# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A keyed ledger read never queues behind window scans (OMN-27462).

Ten keyed reads timed out at 62.5 to 63.2 s with the window topic's one partition at lag 68 to 79:
a rows read naming a ticket, pr or lane and a latest-state read share the window topic with scans
that read and parse thousands of rows. ``command_topic_for_request`` sends a keyed read to the
point lane and leaves the scans on the window lane.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from queue import Queue

import pytest

from omnimarket.models.work_ledger_query import (
    EnumWorkLedgerQueryKind,
    ModelWorkLedgerQueryRequest,
)
from omnimarket.nodes.node_work_ledger_query_effect.handlers.work_ledger_query_lanes import (
    command_topic_for,
    command_topic_for_request,
    load_query_lanes,
)
from tests.unit.nodes.node_work_ledger_query_effect.state_fixtures import request

pytestmark = pytest.mark.unit

CONTRACT = (
    Path(__file__).parents[4]
    / "src/omnimarket/nodes/node_work_ledger_query_effect/contract.yaml"
)
SCAN_S = 0.4
KEYED_BOUND_S = 0.3
ROWS = EnumWorkLedgerQueryKind.ROWS

KEYED = {
    "ticket": request(ROWS, ticket="OMN-27462"),
    "pr": request(ROWS, pr="omnimarket#7727"),
    "lane": request(ROWS, lane="q-lane-1", limit=5),
    "latest-state": request(EnumWorkLedgerQueryKind.LATEST_STATE),
}
SCANS = {
    "default": request(ROWS),
    "paged": request(ROWS, ticket="OMN-27462", page_size=100),
    "full": request(ROWS, ticket="OMN-27462", full=True),
    "lane-union": request(ROWS, lanes=["a", "b"]),
    "term": request(ROWS, term="deploy"),
}


@pytest.mark.parametrize("name", sorted(KEYED))
def test_a_keyed_read_goes_to_the_point_lane(name: str) -> None:
    lanes = load_query_lanes(CONTRACT)
    assert command_topic_for_request(KEYED[name], lanes) == lanes.point_topic


@pytest.mark.parametrize("name", sorted(SCANS))
def test_a_window_scan_stays_on_the_window_lane(name: str) -> None:
    lanes = load_query_lanes(CONTRACT)
    assert command_topic_for_request(SCANS[name], lanes) == lanes.window_topic


def _serve(
    inbox: Queue[tuple[ModelWorkLedgerQueryRequest, float] | None],
    done: dict[int, float],
) -> None:
    """One lane's consumer: strictly one request at a time, as the runtime serves a topic."""
    while True:
        item = inbox.get()
        if item is None:
            return
        req, sent = item
        if req in SCANS.values():
            time.sleep(SCAN_S)  # a scan reads and parses thousands of rows
        done[id(req)] = time.monotonic() - sent


def _keyed_wait(*, split: bool) -> float:
    lanes = load_query_lanes(CONTRACT)
    queues: dict[str, Queue[tuple[ModelWorkLedgerQueryRequest, float] | None]] = {
        lanes.point_topic: Queue(),
        lanes.window_topic: Queue(),
    }
    done: dict[int, float] = {}
    threads = [threading.Thread(target=_serve, args=(q, done)) for q in queues.values()]
    for t in threads:
        t.start()
    for _ in range(5):  # the recorded queue: five scans ahead of the keyed read
        queues[lanes.window_topic].put((SCANS["default"], time.monotonic()))
    keyed = KEYED["ticket"]
    topic = command_topic_for_request(keyed, lanes) if split else lanes.window_topic
    queues[topic].put((keyed, time.monotonic()))
    for q in queues.values():
        q.put(None)
    for t in threads:
        t.join()
    return done[id(keyed)]


def test_a_keyed_read_behind_five_scans_is_answered_within_its_bound() -> None:
    assert _keyed_wait(split=True) < KEYED_BOUND_S


def test_control_one_lane_queues_the_keyed_read_behind_the_scans() -> None:
    assert _keyed_wait(split=False) > 5 * SCAN_S


def test_the_kind_only_picker_still_sends_a_rows_read_to_the_window_lane() -> None:
    lanes = load_query_lanes(CONTRACT)
    assert command_topic_for(ROWS, lanes) == lanes.window_topic
