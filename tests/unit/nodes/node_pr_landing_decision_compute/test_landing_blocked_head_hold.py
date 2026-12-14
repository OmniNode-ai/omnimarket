# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A worker that ends blocked at a head holds that head while its red set is unchanged.

Exemplar: the R1 ladder scenarios in ``test_landing_decision_guards``. Before the hold a
``blocked`` result was counted as an invalid outcome and the same head was dispatched
again with an identical red set (about 25 workers, no merges, 2026-12-11).
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
)
from tests.unit.nodes.node_pr_landing_decision_compute.landing_world import (
    run_scenario,
)

PR = "acme/app#1"
RED = {"ci": "red", "red_class": "product", "red_checks": ["unit", "dod-verify"]}


def _blocked_then_exit() -> list[dict[str, Any]]:
    return [
        {"worker_result": {"pr": PR, "kind": "blocked"}},
        {"process_exit": {"pr": PR}},
    ]


def _dispatches(world: Any) -> int:
    return sum(
        1
        for d in world.decisions
        for a in d.actions
        if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    )


@pytest.mark.unit
def test_blocked_at_same_head_and_red_set_dispatches_no_more_and_holds_once() -> None:
    world = run_scenario(
        {
            "id": "blocked-hold",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [
                {},
                {"events": _blocked_then_exit(), "expect": {"actions": []}},
                {"expect": {"actions": []}},
                {"expect": {"actions": []}},
            ],
        }
    )
    assert _dispatches(world) == 1
    holds = [h for d in world.decisions for h in d.blocked_holds]
    assert len(holds) == 1
    assert holds[0].red_checks == ("dod-verify", "unit")
    assert holds[0].reason == "bare_blocked"


@pytest.mark.unit
def test_two_consecutive_blocked_results_at_one_head_hold_once() -> None:
    # The second blocked result needs a second worker; the hold forbids it, so the
    # scenario proves the stronger claim: after the first, nothing more is dispatched.
    world = run_scenario(
        {
            "id": "blocked-hold-twice",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [{}, {"events": _blocked_then_exit()}, {}, {}, {}],
        }
    )
    assert _dispatches(world) == 1
    assert sum(len(d.blocked_holds) for d in world.decisions) == 1


@pytest.mark.unit
def test_a_changed_head_dispatches_again() -> None:
    world = run_scenario(
        {
            "id": "blocked-hold-new-head",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [
                {},
                {"events": _blocked_then_exit()},
                {},
                {
                    "events": [
                        {"member_push": {"pr": PR}},
                        {
                            "ci": {
                                "pr": PR,
                                "result": "red",
                                "red_checks": ["unit", "dod-verify"],
                            }
                        },
                    ]
                },
            ],
        }
    )
    assert _dispatches(world) == 2


@pytest.mark.unit
def test_a_changed_red_set_at_the_same_head_dispatches_again() -> None:
    world = run_scenario(
        {
            "id": "blocked-hold-new-red",
            "world": {"prs": [{"pr": PR, **RED}]},
            "ticks": [
                {},
                {"events": _blocked_then_exit()},
                {},
                {
                    "events": [
                        {"ci": {"pr": PR, "result": "red", "red_checks": ["lint"]}}
                    ]
                },
            ],
        }
    )
    assert _dispatches(world) == 2
