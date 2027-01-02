# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28678 AC3 (visible checks): one pass through the step's public entry. Frozen."""

from __future__ import annotations

import pytest

from tests.nodes.node_prior_delivery_look_effect.prior_delivery_ports import (
    COMMIT,
    Killed,
    World,
    three,
    waiting,
)


def test_prior_delivery_look_moves_on_over_three_lines() -> None:
    world = three()
    result = world.run()
    assert result.ran
    assert world.looked() == ["a", "b", "c"]
    assert [r.verdict.value for r in world.store.records] == ["finding"] * 3
    assert result.pass_record is not None
    assert (result.pass_record.lines_seen, result.pass_record.judged) == (3, 3)


def test_prior_delivery_look_moves_on_after_a_completed_record() -> None:
    world = three()
    world.run()
    world.run()
    assert world.looked() == ["a", "b", "c"]


def test_prior_delivery_look_moves_on_stores_the_place_before_the_line() -> None:
    world = three()
    world.run()
    assert world.store.events[:2] == ["place:a", "put:a"]


def test_prior_delivery_look_moves_on_when_the_bound_is_reached() -> None:
    world = three(bound=10)
    world.contracts.cost = {"OMN-1": 10.0}
    world.run()
    assert world.looked() == ["a"]
    world.run()
    assert world.looked() == ["a", "b", "c"]


def test_prior_delivery_look_moves_on_past_a_first_line_that_always_fails() -> None:
    world = three(bound=10)
    world.contracts.cost = {"OMN-1": 10.0, "OMN-2": 10.0, "OMN-3": 10.0}
    world.contracts.broken = {"OMN-1"}
    world.run()
    world.run()
    world.run()
    assert [(r.line_id, r.completed) for r in world.store.records] == [
        ("a", False),
        ("b", True),
        ("c", True),
    ]


def test_prior_delivery_look_moves_on_after_being_killed_inside_a_line() -> None:
    world = three()
    world.contracts.kill = {"OMN-1"}
    with pytest.raises(Killed):
        world.run()
    world.contracts.kill = set()
    world.run()
    assert world.looked() == ["b", "c", "a"]


def test_prior_delivery_look_moves_on_and_tries_a_failed_reading_again() -> None:
    world = World(waiting("a", 0, "OMN-1"))
    world.contracts.commit = None
    world.run()
    world.contracts.commit = COMMIT
    world.run()
    assert [(r.completed, r.commit_key) for r in world.store.records] == [
        (False, None),
        (True, COMMIT),
    ]


def test_prior_delivery_look_moves_on_with_the_setting_unset() -> None:
    world = three(bound=None)
    result = world.run()
    assert not result.ran
    assert "not set" in result.reason
    assert world.queue.calls == []
    assert world.store.events == []


def test_prior_delivery_look_moves_on_when_the_queue_read_fails() -> None:
    world = three()
    world.run()
    before = world.store.stored_place
    world.queue.fail = ("index", "time")
    result = world.run()
    record = result.pass_record
    assert record is not None
    assert (record.failed_operation, record.failure_reason) == ("index", "time")
    assert (record.lines_seen, record.judged, record.place) == (0, 0, None)
    assert world.store.stored_place == before


def test_prior_delivery_look_moves_on_when_the_store_refuses_a_record() -> None:
    world = three()
    world.store.refuse = {"b"}
    record = world.run().pass_record
    assert world.looked() == ["a", "c"]
    assert record is not None
    assert record.store_failures == 1
    world.store.refuse = set()
    world.run()
    assert world.looked() == ["a", "c", "b"]
