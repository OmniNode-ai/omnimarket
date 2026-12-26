# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20497 AC6: the landing decision never updates a branch on a merge-queue base.

An update of such a branch voids its checks and its lab proof, and the queue builds
on the latest base anyway.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.unit.nodes.node_pr_landing_decision_compute.landing_world import (
    run_scenario,
)

PR = "acme/plugins#1"
RED = {"ci": "red", "red_class": "product", "red_checks": ["unit"]}


def _scenario(name: str, fields: dict[str, Any], actions: list[str]) -> None:
    run_scenario(
        {
            "id": name,
            "world": {"prs": [{"pr": PR, "merge_queue": True, **fields}]},
            "ticks": [{"expect": {"actions": actions}}],
        }
    )


@pytest.mark.unit
def test_red_behind_head_on_a_queue_base_is_not_updated() -> None:
    _scenario(
        "no-base-update-red",
        {**RED, "merge_state": "behind"},
        [f"dispatch_worker {PR} real_red"],
    )


@pytest.mark.unit
def test_green_behind_head_on_a_queue_base_is_queued_as_it_is() -> None:
    _scenario(
        "no-base-update-green",
        {"ci": "green", "merge_state": "behind"},
        [f"merge {PR} h1"],
    )


@pytest.mark.unit
def test_pending_behind_head_on_a_queue_base_is_left_to_finish() -> None:
    _scenario("no-base-update-pending", {"ci": "pending", "merge_state": "behind"}, [])
