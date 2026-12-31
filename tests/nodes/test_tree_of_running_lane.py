# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tree of a running lane is kept, and the tree of an ended lane goes on (OMN-28798)."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_worktree_lane_running_compute.handlers import (
    handler_worktree_lane_running as handler_module,
)
from omnimarket.nodes.node_worktree_lane_running_compute.handlers.handler_worktree_lane_running import (
    HandlerWorktreeLaneRunning,
)
from omnimarket.nodes.node_worktree_lane_running_compute.models.model_worktree_lane_running import (
    ModelWorktreeLaneRunningRequest,
)

pytestmark = pytest.mark.unit

LANE = "q-example-1640"
CLAIM = f"2026-12-30T10:00:00Z | CLAIM | lane={LANE} | ticket=OMN-1 | host=h9"
END = f"2026-12-30T11:00:00Z | TERMINAL | lane={LANE} | outcome=done"


def _request(*rows: str, **changes: Any) -> ModelWorktreeLaneRunningRequest:
    facts: dict[str, Any] = {
        "folder": LANE,
        "claim_rows": rows,
        "claim_rows_age_seconds": 30,
        "claim_rows_max_age_seconds": 3600,
        "lane_has_process": False,
        "unfinished_receipt_lanes": (),
    }
    facts.update(changes)
    return ModelWorktreeLaneRunningRequest(**facts)


def _decide(*rows: str, **changes: Any) -> tuple[str, bool]:
    result = HandlerWorktreeLaneRunning().handle(_request(*rows, **changes))
    return result.state.value, result.keep


def _claim(lane: str, stamp: str = "2026-12-30T12:00:00Z", extra: str = "") -> str:
    return f"{stamp} | CLAIM | lane={lane} | ticket=OMN-1{extra}"


def test_tree_of_running_lane_with_an_open_claim_naming_no_path_is_kept() -> None:
    assert _decide(CLAIM) == ("running", True)


def test_tree_of_running_lane_claimed_again_after_its_end_is_kept() -> None:
    assert _decide(CLAIM, END, _claim(LANE)) == ("running", True)


def test_tree_of_running_lane_with_claim_and_end_in_the_same_second_is_kept() -> None:
    assert _decide(CLAIM, END.replace("11:00:00", "10:00:00")) == ("running", True)


def test_tree_of_running_lane_ended_lane_goes_on() -> None:
    assert _decide(CLAIM, END) == ("ended", False)


def test_tree_of_running_lane_folder_that_names_no_lane_goes_on() -> None:
    assert _decide(CLAIM, folder="OMN-1") == ("not_a_lane", False)


def test_tree_of_running_lane_reads_only_the_claim_of_exactly_that_lane() -> None:
    assert _decide(CLAIM, END, _claim(f"{LANE}-r2")) == ("ended", False)


@pytest.mark.parametrize(
    "changes",
    [
        {"claim_read_refusal": "the bus did not answer"},
        {"claim_rows_age_seconds": None},
        {"claim_rows_age_seconds": 3601},
        {"claim_rows": ()},
        {"lane_has_process": None},
        {"unfinished_receipt_lanes": None},
    ],
)
def test_tree_of_running_lane_missing_or_stale_fact_keeps(
    changes: dict[str, Any],
) -> None:
    facts = {"claim_rows": (CLAIM, END), **changes}
    rows = facts.pop("claim_rows")
    assert _decide(*rows, **facts) == ("unknown", True)


@pytest.mark.parametrize(
    "changes", [{"lane_has_process": True}, {"unfinished_receipt_lanes": (LANE,)}]
)
def test_tree_of_running_lane_end_row_contradicted_by_the_host_keeps(
    changes: dict[str, Any],
) -> None:
    assert _decide(CLAIM, END, **changes) == ("unknown", True)


@pytest.mark.parametrize(
    "changes", [{"lane_has_process": True}, {"unfinished_receipt_lanes": (LANE,)}]
)
def test_tree_of_running_lane_seen_on_the_host_without_a_claim_keeps(
    changes: dict[str, Any],
) -> None:
    other = _claim("q-other")
    assert _decide(other, **changes) == ("running", True)


@pytest.mark.parametrize("cell", ["successor-of", "resumes"])
def test_tree_of_running_lane_with_an_open_successor_claim_is_kept(cell: str) -> None:
    successor = _claim("q-next", extra=f" | {cell}={LANE}")
    assert _decide(CLAIM, END, successor) == ("running", True)


def test_tree_of_running_lane_named_successor_that_runs_keeps() -> None:
    end = f"{END} | successor=q-next"
    assert _decide(CLAIM, end, _claim("q-next")) == ("running", True)


def test_tree_of_running_lane_named_successor_with_no_claim_keeps() -> None:
    assert _decide(CLAIM, f"{END} | successor=q-next") == ("unknown", True)


def test_tree_of_running_lane_successor_that_ended_goes_on() -> None:
    rows = (
        CLAIM,
        f"{END} | successor=q-next",
        _claim("q-next"),
        "2026-12-30T13:00:00Z | TERMINAL | lane=q-next | outcome=done",
    )
    assert _decide(*rows) == ("ended", False)


def test_tree_of_running_lane_successor_none_goes_on() -> None:
    assert _decide(CLAIM, f"{END} | successor=none") == ("ended", False)


def test_tree_of_running_lane_principal_first_cells_are_read() -> None:
    row = f"2026-12-30T10:00:00Z | CLAIM | principal=dev-x | lane={LANE} | ticket=OMN-1"
    assert _decide(row) == ("running", True)


def test_tree_of_running_lane_unreadable_row_naming_the_lane_keeps() -> None:
    broken = f"CLAIM | lane={LANE} | ticket=OMN-1"
    assert _decide(CLAIM, END, broken) == ("unknown", True)


def test_tree_of_running_lane_decision_reads_each_row_lane_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One pass over the rows, however many lanes they name."""
    original_getter = handler_module._Row.lane.fget
    reads = 0

    def counted(row: Any) -> Any:
        nonlocal reads
        reads += 1
        return original_getter(row)

    monkeypatch.setattr(handler_module._Row, "lane", property(counted))
    rows = tuple(_claim(f"q-other-{n}") for n in range(50))
    result = _decide(*rows)
    assert result == ("not_a_lane", False)
    assert reads <= len(rows)
