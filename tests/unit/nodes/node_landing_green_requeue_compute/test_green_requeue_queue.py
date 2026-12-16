# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The green requeue compute: a green head the merge queue dropped is re-admitted (rows built from the recorded ticks).

The recorded controller ticks 16464 to 16763 hold seven green_requeue rows with outcome readmitted; the cases
below read that count from the pinned fixture and drive seven distinct green drops through the node.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_landing_green_requeue_compute.handlers.handler_landing_green_requeue import (
    MAX_GREEN_REQUEUES,
    HandlerLandingGreenRequeue,
)
from omnimarket.nodes.node_landing_green_requeue_compute.models.model_landing_green_requeue import (
    ModelLandingGreenRequeueRequest,
)

pytestmark = pytest.mark.unit

RECORDED = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "landing_act_inventory"
    / "recorded_ticks.json"
)
NOW = "2026-12-15T12:00:00Z"


def _live(n: int, **kw: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "head": f"{n:040x}",
        "state": "OPEN",
        "rollup": "SUCCESS",
        "mergeable": "MERGEABLE",
        "merge_state": "CLEAN",
        "queue_rejected": True,
        "queue_ejected_at": "2026-12-15T11:00:00Z",
    }
    body.update(kw)
    return body


def _run(live: dict[str, Any], green: dict[str, Any] | None = None) -> Any:
    return HandlerLandingGreenRequeue().handle(
        ModelLandingGreenRequeueRequest.model_validate(
            {"live": live, "now": NOW, "green": green or {}}
        )
    )


def test_queue_green_requeue_readmits_the_recorded_count_of_green_drops() -> None:
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))["performed"][
        "green_requeue:readmitted"
    ]
    assert recorded == 7
    result = _run({f"omnimarket#{n}": _live(n) for n in range(1, recorded + 1)})
    rows = [r for r in result.rows if r["outcome"] == "readmitted"]
    assert len(rows) == recorded
    assert {r["kind"] for r in rows} == {"green_requeue"}
    assert len(result.green_readmit) == recorded
    assert rows[0]["subject"] == "OmniNode-ai/omnimarket#1"
    assert (rows[0]["requeue_n"], rows[0]["requeue_max"]) == (1, MAX_GREEN_REQUEUES)


def test_queue_green_requeue_is_spent_after_the_budget_and_never_for_a_red_or_conflicted_head() -> (
    None
):
    green = {
        "omnimarket#1": {
            "head": f"{1:040x}",
            "n": MAX_GREEN_REQUEUES,
            "ejected_at": "2026-12-15T10:00:00Z",
        }
    }
    spent = _run({"omnimarket#1": _live(1)}, green)
    assert [r["outcome"] for r in spent.rows] == ["spent"]
    assert spent.green_readmit == frozenset()
    for kw in (
        {"rollup": "FAILURE"},
        {"mergeable": "CONFLICTING"},
        {"merge_state": "DIRTY"},
        {"queue_ejected_at": ""},
    ):
        assert _run({"omnimarket#1": _live(1, **kw)}).rows == (), kw


def test_queue_green_requeue_holds_a_head_for_a_base_red_and_keeps_a_grant_until_the_next_drop() -> (
    None
):
    held = _run(
        {"omnimarket#1": _live(1, base_blocked={"checks": ["x"], "lifted": False})}
    )
    assert held.rows == ()
    first = _run({"omnimarket#1": _live(1)})
    again = _run({"omnimarket#1": _live(1)}, first.green)
    assert again.rows == ()
    assert again.green_readmit == frozenset({"omnimarket#1"})


def test_queue_transient_drop_is_readmitted_at_most_twice_a_head() -> None:
    live = {
        "omnimarket#1": _live(
            1, queue_transient={"ejected_at": "2026-12-15T11:00:00Z", "checks": ["a"]}
        )
    }
    result = HandlerLandingGreenRequeue().handle(
        ModelLandingGreenRequeueRequest.model_validate({"live": live, "now": NOW})
    )
    assert result.transient_readmit == frozenset({"omnimarket#1"})
    assert result.transient["omnimarket#1"]["n"] == 1
