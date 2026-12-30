# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27767: the owner verdict over the real tick_16995.jsonl controller tick."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_landing_pr_owner_verdict_compute.handlers.handler_landing_pr_owner_verdict import (
    HandlerLandingPrOwnerVerdict,
)
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictRequest,
    ModelLandingPrOwnerVerdictResult,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "tick_16995.jsonl"


def _load_fixture() -> dict[str, Any]:
    return json.loads(_FIXTURE.read_text())


def _request(**over: object) -> ModelLandingPrOwnerVerdictRequest:
    fx = _load_fixture()
    base: dict[str, object] = {
        "now": "2026-12-16T23:46:08Z",
        "tick_at": fx["ts"],
        "pr_reasons": fx["pr_reasons"],
        "worker_gated": fx["worker_gated"],
        "deferred": fx["landing_classes"]["deferred"],
        "leases": {
            "omniclaude#2425": "lease-a",
            "omniclaude#2487": "lease-b",
        },
        "prs": sorted(fx["pr_reasons"]),
    }
    base.update(over)
    return ModelLandingPrOwnerVerdictRequest.model_validate(base)


def _cells(result: ModelLandingPrOwnerVerdictResult) -> dict[str, tuple[str, str]]:
    return {r.pr: (r.owner, r.action) for r in result.rows}


def test_real_tick_controller_words() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    for pr in (
        "omniclaude#2425",
        "omniclaude#2487",
        "omnimarket#7828",
        "omnimarket#8041",
        "omniclaude#2505",
        "omniclaude#2444",
    ):
        assert cells[pr][0] == "controller", pr


def test_real_tick_needs_a_push() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    for pr in ("omnimarket#7868", "omnibase_infra#2387", "omnimarket#7900"):
        assert cells[pr] == ("no live owner", "needs a push"), pr


def test_real_tick_external() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    assert cells["omnibase_infra#2413"][1] == "wait for omnibase_infra#1994"


def test_real_tick_goal_paused() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    assert cells["omnibase_core#193"] == ("goal list", "goal list")
    assert cells["omnibase_infra#2391"] == ("goal list", "goal list")


def test_real_tick_deferred() -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request()))
    assert cells["omnimarket#7901"] == ("controller", "deferred by class budget")


def test_real_tick_every_pr_has_a_row() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(_request())
    assert len(result.rows) == 14


def test_stale_tick_copy_older_than_controller_host() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(
        _request(
            now="2026-12-16T23:46:08Z",
            controller_tick_at="2026-12-17T08:36:00Z",
        )
    )
    assert result.status == "stale"
    assert result.rows == []
    assert "2026-12-17T08:36:00Z" in result.refusal


def test_stale_tick_copy_equal_to_controller_host_is_read() -> None:
    result = HandlerLandingPrOwnerVerdict().handle(
        _request(
            now="2026-12-16T23:46:08Z",
            controller_tick_at="2026-12-16T23:45:08Z",
        )
    )
    assert result.status == "read"
