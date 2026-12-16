# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A tick past its declared wall-clock budget defers the heavy optional phases (OMN-20413).

The timing samples are the controller's recorded ticks.jsonl rows of 2026-12-15: tick 16728 (read_ledger_s 92.0,
pre_heal_s 155.6, decide_s 221.1, perform_merge_s 111.0, total_s 929.8) and tick 16729 (read_ledger_s 84.5,
escalation_s 97.9, release_s 116.7, total_s 523.1).
"""

from omnimarket.nodes.node_landing_tick_bounds_compute.handlers import (
    handler_landing_tick_bounds as tick_bounds,
)

TICK_16728 = [
    ("read_ledger_s", 92.0),
    ("pre_heal_s", 155.6),
    ("decide_s", 221.1),
    ("perform_merge_s", 111.0),
]
TICK_16729 = [
    ("read_ledger_s", 84.5),
    ("escalation_s", 97.9),
    ("release_s", 116.7),
    ("decide_s", 10.0),
    ("perform_merge_s", 20.0),
]


def test_over_budget_defers_pre_heal_and_still_reads_decides_and_merges() -> None:
    got = tick_bounds.replay_with_budget(
        TICK_16728, {"LANDING_TICK_DEFER_AFTER_S": "90"}
    )
    assert got.deferred == ["pre_heal"]
    assert got.ran == ["read_ledger", "decide", "perform_merge"]
    assert got.total_s == 92.0 + 221.1 + 111.0
    assert got.receipt() == {
        "defer_after_s": 90.0,
        "deferred": ["pre_heal"],
        "elapsed_s": got.total_s,
    }


def test_escalation_and_release_defer_once_elapsed_passes_the_budget() -> None:
    got = tick_bounds.replay_with_budget(
        TICK_16729, {"LANDING_TICK_DEFER_AFTER_S": "150"}
    )
    assert got.ran == ["read_ledger", "escalation", "decide", "perform_merge"]
    assert got.deferred == ["release"]


def test_inside_budget_defers_nothing_and_default_is_the_tick_interval() -> None:
    assert tick_bounds.defer_after_s({}) == 300.0
    got = tick_bounds.replay_with_budget(TICK_16729, {})
    assert got.deferred == []
    assert got.receipt()["deferred"] == []


def test_read_decide_and_merge_are_never_deferred_at_zero_budget() -> None:
    got = tick_bounds.replay_with_budget(
        TICK_16728, {"LANDING_TICK_DEFER_AFTER_S": "0"}
    )
    assert {"read_ledger", "decide", "perform_merge"} <= set(got.ran)
    assert got.deferred == ["pre_heal"]
    assert tick_bounds.defer_after_s({"LANDING_TICK_DEFER_AFTER_S": "x"}) == 300.0
