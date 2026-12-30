# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node keeps one shared copy of each ticket it read (OMN-27938 AC6)."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from omnimarket.handlers.ticket_read_copies import TicketReadCopies
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from tests.nodes.node_create_ticket.linear_wire_fake import (
    NOW,
    Clock,
    Handler,
    Linear,
    use_store,
)

pytestmark = pytest.mark.unit

_CEILING = {"read_copy_max_age_ceiling_s": 900}


class _Node:
    """One node: a handler per request, as the bus effect builds them, over one copy."""

    def __init__(self) -> None:
        self.clock = Clock()
        self.copies = TicketReadCopies(clock=self.clock)

    def handle(self, **fields: object) -> ModelCreateTicketResult:
        return Handler(read_copies=self.copies).handle(
            ModelCreateTicketRequest.model_validate(fields)
        )

    def read(self, **fields: object) -> ModelCreateTicketResult:
        return self.handle(operation="read", ticket_id="OMN-2", **fields)


@pytest.fixture
def linear(monkeypatch: pytest.MonkeyPatch) -> Linear:
    use_store(monkeypatch, dict(_CEILING))
    return Linear(monkeypatch)


def test_a_copy_young_enough_answers_with_no_request(linear: Linear) -> None:
    node = _Node()
    node.read()
    node.clock.advance(120)
    again = node.read(max_age_s=600)
    assert linear.count == 1
    assert (again.read_at, again.age_s) == (NOW, 120.0)
    assert again.state_history_read
    assert again.relations_read


def test_a_batch_fills_and_is_answered_from_the_copy(linear: Linear) -> None:
    node = _Node()
    node.handle(operation="read_batch", ticket_ids=["OMN-2", "OMN-3"])
    node.clock.advance(5)
    batch = node.handle(
        operation="read_batch", ticket_ids=["OMN-2", "OMN-3"], max_age_s=60
    ).batch
    assert linear.count == 2
    assert [(e.read, e.read_at, e.age_s) for e in batch] == [(True, NOW, 5.0)] * 2
    assert node.read(max_age_s=60).state_history_read
    assert linear.count == 2


@pytest.mark.parametrize("fields", [{}, {"max_age_s": 0}])
def test_no_max_age_reads_live_and_says_nothing_of_a_copy(
    linear: Linear, fields: dict[str, object]
) -> None:
    node = _Node()
    node.read()
    again = node.read(**fields)
    assert linear.count == 2
    dumped = again.model_dump(mode="json")
    # A caller built before this change forbids unknown fields.
    assert "read_at" not in dumped
    assert "age_s" not in dumped


def test_a_copy_older_than_the_caller_allows_is_read_again(linear: Linear) -> None:
    node = _Node()
    node.read()
    node.clock.advance(61)
    again = node.read(max_age_s=60)
    assert linear.count == 2
    assert again.age_s == 0.0


@pytest.mark.parametrize(
    ("document", "expected"),
    [({"read_copy_max_age_ceiling_s": 30}, 2), (None, 2), (dict(_CEILING), 1)],
)
def test_the_settings_store_holds_the_ceiling_on_a_copys_age(
    monkeypatch: pytest.MonkeyPatch,
    document: dict[str, object] | None,
    expected: int,
) -> None:
    linear = Linear(monkeypatch)
    use_store(monkeypatch, document)
    node = _Node()
    node.read()
    node.clock.advance(40)
    node.read(max_age_s=600)
    assert linear.count == expected


def test_two_reads_in_flight_share_one_request(linear: Linear) -> None:
    node = _Node()
    linear.gate = threading.Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(node.read)
        assert linear.arrived.wait(10)
        second = pool.submit(node.read)
        time.sleep(0.5)
        linear.gate.set()
        results = [first.result(10), second.result(10)]
    assert linear.count == 1
    assert [r.ticket_id for r in results] == ["OMN-2", "OMN-2"]


def test_a_write_through_the_node_drops_the_copy(linear: Linear) -> None:
    node = _Node()
    node.read()
    node.handle(operation="comment", ticket_id="OMN-2", body="a note")
    writes = linear.count
    node.read(max_age_s=600)
    assert linear.count == writes + 1


def test_a_write_to_a_child_drops_the_parents_copy(linear: Linear) -> None:
    node = _Node()
    node.read()
    node.handle(operation="comment", ticket_id="OMN-9", body="a note")
    writes = linear.count
    node.read(max_age_s=600)
    assert linear.count == writes + 1
