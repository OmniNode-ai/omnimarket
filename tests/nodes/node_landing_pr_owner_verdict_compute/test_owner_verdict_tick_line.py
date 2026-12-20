# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27723: the owner verdict reads one recorded ticks.jsonl line (tick 16995, 2026-12-16T23:45:08Z)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_landing_pr_owner_verdict_compute.handlers.handler_landing_pr_owner_verdict import (
    HandlerLandingPrOwnerVerdict,
)
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictRequest,
    ModelLandingPrOwnerVerdictResult,
)

LINE = (
    (Path(__file__).parent / "fixtures" / "tick_16995_line.jsonl").read_text().strip()
)
NEWEST = "2026-12-16T23:45:08Z"


def _read(**over: object) -> ModelLandingPrOwnerVerdictResult:
    base: dict[str, object] = {
        "now": "2026-12-16T23:46:00Z",
        "tick_line": LINE,
    }
    base.update(over)
    return HandlerLandingPrOwnerVerdict().handle(
        ModelLandingPrOwnerVerdictRequest.model_validate(base)
    )


def _cells(result: ModelLandingPrOwnerVerdictResult) -> dict[str, tuple[str, str]]:
    return {r.pr: (r.owner, r.action) for r in result.rows}


def test_recorded_tick_maps_every_pr_to_one_owner_and_action_cell() -> None:
    result = _read()
    assert result.status == "read"
    assert len(result.rows) == 14
    cells = _cells(result)
    for pr in (
        "repo-b#2425",
        "repo-b#2487",
        "omnimarket#7828",
        "omnimarket#8041",
        "repo-b#2505",
        "repo-b#2444",
        "omnimarket#8000",
    ):
        assert cells[pr][0] == "controller", pr


def test_recorded_tick_named_gates_goal_list_external_and_deferred() -> None:
    cells = _cells(_read())
    assert cells["omnimarket#7868"][1] == "needs a push"
    assert cells["repo-c#2387"][1] == "needs a push"
    assert cells["repo-c#2413"][1] == "wait for repo-c#1994"
    assert cells["repo-d#193"] == ("goal list", "goal list")
    assert cells["repo-c#2391"] == ("goal list", "goal list")
    assert cells["omnimarket#8001"][1] == "deferred by class budget"


def test_recorded_tick_lease_is_named_for_a_running_worker() -> None:
    row = next(r for r in _read().rows if r.pr == "repo-b#2425")
    assert "64671" in row.detail


def test_unmapped_word_is_named_unread_not_owned() -> None:
    row = next(r for r in _read().rows if r.pr == "repo-b#2494")
    assert row.owner == "no live owner"
    assert "red:product" in row.action


def test_stale_tick_older_than_ten_minutes_is_refused_and_names_age() -> None:
    result = _read(now="2026-12-16T23:55:09Z")
    assert result.status == "stale"
    assert result.rows == []
    assert "601" in result.refusal


def test_stale_tick_copy_older_than_controller_host_is_refused() -> None:
    result = _read(copy_newest_at="2026-12-16T08:36:00Z", controller_newest_at=NEWEST)
    assert result.status == "stale"
    assert result.rows == []
    assert "2026-12-16T08:36:00Z" in result.refusal


def test_stale_tick_copy_equal_to_controller_host_is_read() -> None:
    result = _read(copy_newest_at=NEWEST, controller_newest_at=NEWEST)
    assert result.status == "read"
