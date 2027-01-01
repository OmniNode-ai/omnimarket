# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lane not marked P0 takes no free place that a waiting P0 queue line needs (OMN-24520).

The recorded shape: a P0 line was refused for want of a free place while unmarked lanes started
around it, because each launcher saw only the waiting marks of its own host. The placement request
now carries the count of P0 lines waiting in the shared queue record.
"""

from __future__ import annotations

from typing import Any

from omnimarket.models.remote_lane_placement import (
    EnumRemoteLaneOutcome,
    ModelRemoteLanePlacementRequest,
    ModelRemoteLanePlacementResult,
)
from omnimarket.nodes.node_lab_placement_compute.handlers.handler_lab_lane_priority import (
    HandlerLabLanePriority,
)
from omnimarket.nodes.node_lab_placement_compute.models.model_lab_lane_priority import (
    ModelLanePriorityRequest,
)
from omnimarket.nodes.node_remote_lane_compute.handlers.handler_remote_lane_placement import (
    HandlerRemoteLanePlacement,
)


def _reading(name: str, slots: int, **over: Any) -> dict[str, Any]:
    return {
        "name": name,
        "engines": ["claude_sonnet"],
        "lane_slots": slots,
        "lane_cap": 4,
        "rank_free": 1.0,
        "mem_avail_gb": 32.0,
        **over,
    }


def _place(
    readings: list[dict[str, Any]], **over: Any
) -> ModelRemoteLanePlacementResult:
    return HandlerRemoteLanePlacement().handle(
        ModelRemoteLanePlacementRequest.model_validate(
            {"engine": "claude_sonnet", "readings": readings, **over}
        )
    )


def test_one_free_place_and_one_waiting_p0_line_refuses_an_unmarked_lane() -> None:
    result = _place([_reading("host-a", 1), _reading("host-b", 0)], waiting_p0_lines=1)
    assert result.host is None
    assert result.outcome == EnumRemoteLaneOutcome.NO_HOST
    assert result.refusal is not None
    assert result.refusal.startswith("PRIORITY-HOLDBACK:")
    assert "1 waiting P0 line" in result.refusal
    verdicts = {v.host: v.reason for v in result.verdicts}
    assert verdicts == {"host-a": result.refusal, "host-b": "no-lane-slot"}


def test_the_p0_lane_takes_the_one_free_place() -> None:
    result = _place([_reading("host-a", 1)], waiting_p0_lines=1, p0=True)
    assert result.host == "host-a"


def test_a_place_beyond_the_waiting_p0_lines_is_taken() -> None:
    """Free places are counted across the pool, not on the picked host alone."""
    result = _place([_reading("host-a", 1), _reading("host-b", 1)], waiting_p0_lines=1)
    assert result.outcome == EnumRemoteLaneOutcome.ADMITTED


def test_a_pinned_lane_is_judged_on_the_pool_not_the_pinned_host() -> None:
    result = _place(
        [_reading("host-a", 1), _reading("host-b", 3)],
        waiting_p0_lines=2,
        pinned_host="host-a",
    )
    assert result.host == "host-a"


def test_a_place_on_a_host_that_takes_no_lane_is_not_counted() -> None:
    result = _place(
        [
            _reading("host-a", 1),
            _reading("host-b", 3, lane_admission_refusal="disk full"),
        ],
        waiting_p0_lines=1,
    )
    assert result.host is None


def test_no_waiting_p0_line_places_as_before() -> None:
    assert _place([_reading("host-a", 1)]).host == "host-a"


def test_the_engine_ladder_reports_the_holdback_as_the_rung_reason() -> None:
    result = _place(
        [_reading("host-a", 1)],
        waiting_p0_lines=1,
        ladder={"lane": "lane-a", "ceiling": "sonnet", "claude_required": True},
    )
    assert result.host is None
    held = [r for r in result.rungs if r.engine == "sonnet"]
    assert held[0].reason.startswith("held: PRIORITY-HOLDBACK:")


def test_a_p0_lines_lane_is_not_classed_other() -> None:
    result = HandlerLabLanePriority().handle(ModelLanePriorityRequest(p0=True))
    assert result.priority_class == "factory-unblock"
    assert result.source == "p0-line"


def test_an_unmarked_lane_keeps_its_class() -> None:
    result = HandlerLabLanePriority().handle(ModelLanePriorityRequest())
    assert result.priority_class == "other"
