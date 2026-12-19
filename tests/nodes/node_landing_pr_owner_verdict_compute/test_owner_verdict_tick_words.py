# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27723: the owner verdict over a recorded controller tick (the gated, red and decorated words)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_landing_pr_owner_verdict_compute.handlers.handler_landing_pr_owner_verdict import (
    HandlerLandingPrOwnerVerdict,
)
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictRequest,
    ModelLandingPrOwnerVerdictResult,
)

_TICK_PATH = Path(__file__).parent / "fixtures" / "controller_tick.json"


@pytest.fixture(scope="module")
def tick() -> dict[str, Any]:
    return json.loads(_TICK_PATH.read_text())


def _request_from_tick(tick: dict[str, Any]) -> ModelLandingPrOwnerVerdictRequest:
    return ModelLandingPrOwnerVerdictRequest.model_validate(
        {
            "now": tick["ts"],
            "tick_at": tick["ts"],
            "pr_reasons": tick["pr_reasons"],
            "worker_gated": tick.get("worker_gated", {}),
            "deferred": tick.get("landing_classes", {}).get("deferred", []),
            "leases": {},
            "prs": [],
        }
    )


def _cells(result: ModelLandingPrOwnerVerdictResult) -> dict[str, tuple[str, str]]:
    return {r.pr: (r.owner, r.action) for r in result.rows}


def test_every_pr_of_the_tick_gets_a_row_with_non_empty_owner_and_action(
    tick: dict[str, Any],
) -> None:
    result = HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick))
    assert len(result.rows) == len(tick["pr_reasons"])
    for row in result.rows:
        assert row.owner, f"empty owner for {row.pr}"
        assert row.action, f"empty action for {row.pr}"


def test_worker_running_pr_never_reads_no_live_owner(tick: dict[str, Any]) -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick)))
    for pr, reason in tick["pr_reasons"].items():
        if reason.startswith("worker_running"):
            assert cells[pr][0] != "no live owner", pr
    # repo_i#2525 has worker_gated head_cap but still reads controller
    assert cells["repo_i#2525"][0] == "controller"
    assert tick["worker_gated"]["repo_i#2525"] == "head_cap"


def test_red_class_pr_reads_no_worker_and_action_contains_class(
    tick: dict[str, Any],
) -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick)))
    for pr, reason in tick["pr_reasons"].items():
        if reason.startswith("red:"):
            # Extract the class from "red:<class>"
            cls = reason.split(":", 1)[1]
            assert cells[pr][0] == "no worker", pr
            assert cls in cells[pr][1], pr


def test_head_cap_gated_pr_reads_needs_a_push(tick: dict[str, Any]) -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick)))
    capped = [
        p
        for p, g in tick["worker_gated"].items()
        if g == "head_cap" and "worker_running" not in tick["pr_reasons"][p]
    ]
    assert capped
    for pr in capped:
        assert cells[pr] == ("no live owner", "needs a push"), pr


def _synthetic(reason: str, gate: str = "") -> tuple[str, str]:
    req = ModelLandingPrOwnerVerdictRequest.model_validate(
        {
            "now": "2026-12-16T23:46:00Z",
            "tick_at": "2026-12-16T23:45:08Z",
            "pr_reasons": {"repo#1": reason},
            "worker_gated": {"repo#1": gate} if gate else {},
            "prs": ["repo#1"],
        }
    )
    return _cells(HandlerLandingPrOwnerVerdict().handle(req))["repo#1"]


@pytest.mark.parametrize(
    ("reason", "gate"),
    [
        ("gated:worker_gate:no_result_file", "no_result_file"),
        ("gated:worker_gate:escalation_exhausted", "escalation_exhausted"),
        ("conflicting", ""),
        ("gated:worker_gate:head_cap", "head_cap"),
    ],
)
def test_needs_a_push_words(reason: str, gate: str) -> None:
    assert _synthetic(reason, gate) == ("no live owner", "needs a push")


def test_worker_gated_is_an_owner_source_when_the_reason_is_not_mapped() -> None:
    assert _synthetic("gated:retarget", "head_cap") == ("no live owner", "needs a push")


def test_external_gate_pr_reads_wait_for_ref(tick: dict[str, Any]) -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick)))
    refs = {
        pr: reason.split("external:", 1)[1]
        for pr, reason in tick["pr_reasons"].items()
        if "external:" in reason
    }
    assert refs
    for pr, ref in refs.items():
        assert cells[pr][1] == f"wait for {ref}", pr


def test_goal_paused_reads_goal_list(tick: dict[str, Any]) -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick)))
    paused = [p for p, r in tick["pr_reasons"].items() if "goal_paused" in r]
    assert paused
    for pr in paused:
        assert cells[pr] == ("goal list", "goal list"), pr


def test_deferred_reads_deferred_by_class_budget(tick: dict[str, Any]) -> None:
    cells = _cells(HandlerLandingPrOwnerVerdict().handle(_request_from_tick(tick)))
    deferred = tick["landing_classes"]["deferred"]
    assert deferred
    for pr in deferred:
        assert cells[pr][1] == "deferred by class budget", pr
