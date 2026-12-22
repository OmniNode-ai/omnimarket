# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict-base slot against the controller's recorded ticks (OMN-27678 AC1).

``recorded_strict_slot_rows.json`` holds the update_branch rows the landing controller's decision log kept for ticks 16464,
16465, 16481, 16482, 16575 and 16596. Each tick is rebuilt as the node's request (the recorded effect outcome and the
recorded deferral of each row are its inputs) and the node's rows must equal the recorded ones. No tick of that window
recorded a rerun or a cascade rerun, so those rows are built from the S-series scenario ticks the workflow replay reads.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from omnimarket.nodes.node_pr_landing_cascade_rerun_plan_compute.handlers.handler_pr_landing_cascade_rerun_plan import (
    HandlerPrLandingCascadeRerunPlan,
)
from omnimarket.nodes.node_pr_landing_cascade_rerun_plan_compute.models.model_cascade_rerun_plan import (
    ModelCascadeRerunPlanRequest,
)
from omnimarket.nodes.node_pr_landing_rerun_request_compute.handlers.handler_pr_landing_rerun_turn import (
    HandlerPrLandingRerunTurn,
)
from omnimarket.nodes.node_pr_landing_rerun_request_compute.models.model_rerun_turn import (
    ModelRerunTurnRequest,
)
from omnimarket.nodes.node_pr_landing_strict_slot_effect.handlers.handler_pr_landing_strict_slot import (
    HandlerPrLandingStrictSlot,
)
from omnimarket.nodes.node_pr_landing_strict_slot_effect.models.model_strict_slot import (
    ModelStrictSlotRequest,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).resolve().parents[3] / "fixtures"
RECORDED: dict[str, list[dict[str, Any]]] = json.loads(
    (FIXTURES / "landing_act_inventory" / "recorded_strict_slot_rows.json").read_text(
        encoding="utf-8"
    )
)["ticks"]
S25 = json.loads(
    (
        FIXTURES
        / "pr_landing_tick_replay"
        / "scenario_s25_shared_red_changed_verdict.json"
    ).read_text(encoding="utf-8")
)
CELLS = (
    "kind",
    "subject",
    "head_sha",
    "outcome",
    "detail",
    "strict_deferred",
    "strict_base",
)


def _recorded_cells(row: dict[str, Any]) -> tuple[Any, ...]:
    defaults = {"strict_deferred": False, "strict_base": None}
    return tuple(row.get(c, defaults.get(c)) for c in CELLS)


def _request(rows: list[dict[str, Any]]) -> ModelStrictSlotRequest:
    base_of: dict[int, str] = {}
    deferred: dict[int, str] = {}
    details: dict[int, str] = {}
    results: dict[int, dict[str, str]] = {}
    for i, row in enumerate(rows):
        base = row.get("strict_base")
        if base:
            base_of[i] = base
        if row["outcome"] == "deferred":
            deferred[i] = base
            if "cap 1 per tick reached" not in row["detail"]:
                details[i] = row["detail"]
        else:
            results[i] = {"outcome": row["outcome"], "detail": row["detail"]}
    return ModelStrictSlotRequest.model_validate(
        {
            "now": datetime(2026, 12, 14, 7, 16, 23, tzinfo=UTC),
            "cap": 1,
            "row_detail_chars": 200,
            "actions": [
                {k: row[k] for k in ("kind", "subject", "head_sha")} for row in rows
            ],
            "plan": {
                "base_of": base_of,
                "deferred_updates": deferred,
                "held": {},
                "holding": {},
                "details": details,
                "fixes": {},
                "order": list(range(len(rows))),
                "yielded": [],
                "slot": {},
            },
            "results": results,
            "records": [],
        }
    )


def test_strict_recorded_window_holds_every_named_tick_and_outcome() -> None:
    assert sorted(RECORDED) == ["16464", "16465", "16481", "16482", "16575", "16596"]
    seen = {row["outcome"] for rows in RECORDED.values() for row in rows}
    assert seen == {"updated", "skipped", "deferred", "failed"}


@pytest.mark.parametrize("tick", sorted(RECORDED))
def test_strict_slot_rows_equal_the_recorded_controller_rows(tick: str) -> None:
    recorded = RECORDED[tick]
    result = HandlerPrLandingStrictSlot(MagicMock()).handle(_request(recorded))
    got = [tuple(getattr(r, c) for c in CELLS) for r in result.rows]
    assert got == [_recorded_cells(r) for r in recorded]
    assert sorted(result.slot_record) == sorted(
        {
            r["subject"].split("/", 1)[-1]
            for r in recorded
            if r.get("strict_base") and r["outcome"] == "updated"
        }
    )


def _scenario_reruns() -> list[dict[str, Any]]:
    return [a for a in S25["decision"]["actions"] if a["kind"] == "rerun"]


def test_strict_rerun_turn_over_the_scenario_tick_reruns_each_head() -> None:
    reruns = _scenario_reruns()
    assert reruns
    for action in reruns:
        short = action["subject"].split("/", 1)[-1]
        turn = {k: action[k] for k in ("kind", "subject", "head_sha")}
        turn["row_detail_chars"] = 200
        plain = HandlerPrLandingRerunTurn().handle(
            ModelRerunTurnRequest.model_validate(turn)
        )
        assert (plain.next_action, plain.head_sha) == ("rerun", action["head_sha"])
        pushed = HandlerPrLandingRerunTurn().handle(
            ModelRerunTurnRequest.model_validate(
                {
                    **turn,
                    "fix_updates": {
                        short: {"head_sha": action["head_sha"], "fix": "app#1"}
                    },
                }
            )
        )
        assert pushed.next_action == "update_branch"


def test_strict_cascade_rerun_rows_over_the_scenario_tick() -> None:
    heads = {a["subject"].split("/", 1)[-1]: a["head_sha"] for a in _scenario_reruns()}
    plan = HandlerPrLandingCascadeRerunPlan().handle(
        ModelCascadeRerunPlanRequest.model_validate(
            {
                "actions": [],
                "rerun_now": heads,
                "shared_base_wait": [],
                "results": {s: {"outcome": "rerun", "detail": "queued"} for s in heads},
            }
        )
    )
    assert [(r.kind, r.subject, r.head_sha, r.outcome) for r in plan.rows] == [
        ("cascade_rerun", s, heads[s], "rerun") for s in sorted(heads)
    ]
