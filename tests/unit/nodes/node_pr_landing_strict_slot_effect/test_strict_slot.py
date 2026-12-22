# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The strict-base update slot: the rows one tick's branch updates leave, the slot record the next tick reads, and the release of
deferred updates (act inventory rows update_branch, rerun, cascade_rerun).

Each case below is built from the landing controller script's own branch at the line named in its id, one case per kind
and outcome the inventory lists; the recorded rows of the ticket's ticks are in ``test_strict_recorded_ticks.py``. The expected
rows are the cells that branch writes: kind, subject, head_sha, outcome, detail, strict_deferred and strict_base.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from omnimarket.nodes.node_pr_landing_strict_slot_effect.handlers.handler_pr_landing_strict_slot import (
    HandlerPrLandingStrictSlot,
)
from omnimarket.nodes.node_pr_landing_strict_slot_effect.models.model_strict_slot import (
    ModelStrictSlotRequest,
    ModelStrictSlotResult,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 14, 5, 41, 6, tzinfo=UTC)
STAMP = "2026-12-14T05:41:06Z"
HEAD = "a" * 40
FRESH = "b" * 40
SUBJECT = "OmniNode-ai/omnimarket#1"
KEY = "omnimarket:dev"


def _plan(**over: Any) -> dict[str, Any]:
    plan: dict[str, Any] = {
        "base_of": {},
        "deferred_updates": {},
        "held": {},
        "holding": {},
        "details": {},
        "fixes": {},
        "order": [0],
        "yielded": [],
        "slot": {},
    }
    plan.update(over)
    return plan


def _request(**over: Any) -> ModelStrictSlotRequest:
    body: dict[str, Any] = {
        "now": NOW,
        "row_detail_chars": 200,
        "actions": [{"kind": "update_branch", "subject": SUBJECT, "head_sha": HEAD}],
        "plan": _plan(base_of={0: KEY}),
        "results": {0: {"outcome": "updated", "detail": f"{HEAD[:7]} -> {FRESH[:7]}"}},
        "records": [{"pr": SUBJECT, "update_heads": [HEAD]}],
    }
    body.update(over)
    return ModelStrictSlotRequest.model_validate(body)


def _handle(**over: Any) -> ModelStrictSlotResult:
    return HandlerPrLandingStrictSlot(MagicMock()).handle(_request(**over))


def _cells(result: ModelStrictSlotResult) -> list[tuple[str, str, str]]:
    return [(r.kind, r.subject, r.outcome) for r in result.rows]


def test_strict_update_branch_updated_row_and_the_slot_record_the_next_tick_reads() -> (
    None
):
    """handler.py:1627-1630 and 1690-1702: a strict base's update runs after the merges; its row carries strict_base."""
    result = _handle()
    assert result.turns == {0: "update_after_merges"}
    assert _cells(result) == [("update_branch", SUBJECT, "updated")]
    assert result.rows[0].strict_base == KEY
    assert result.rows[0].head_sha == HEAD
    entry = result.slot_record["omnimarket#1"]
    assert (
        entry.from_head is None
    )  # the detail names the fresh head, so none is awaited
    assert entry.fresh == (FRESH[:7],)
    assert entry.updated_at == STAMP
    assert result.released_records[0].update_heads == (HEAD,)


def test_strict_update_branch_updated_without_a_named_head_awaits_a_fresh_one() -> None:
    result = _handle(results={0: {"outcome": "updated", "detail": "merged base"}})
    entry = result.slot_record["omnimarket#1"]
    assert entry.from_head == HEAD
    assert entry.fresh == ()


@pytest.mark.parametrize("outcome", ["skipped", "failed"])
def test_strict_update_branch_skipped_and_failed_rows_leave_no_slot_entry(
    outcome: str,
) -> None:
    """handler.py:1699-1702: the row carries the effect's own outcome; only an updated head enters the slot record."""
    result = _handle(
        results={0: {"outcome": outcome, "detail": "already current with the base"}}
    )
    assert _cells(result) == [("update_branch", SUBJECT, outcome)]
    assert result.slot_record == {}


def test_strict_update_branch_deferred_row_and_the_release_of_the_deferred_head() -> (
    None
):
    """handler.py:1618-1626 and landing_controller.py:5629: a deferred update is a row, and its head leaves update_heads."""
    result = _handle(
        plan=_plan(
            base_of={0: KEY}, deferred_updates={0: KEY}, details={0: "yields the slot"}
        ),
        results={},
    )
    assert result.turns == {0: "deferred"}
    row = result.rows[0]
    assert (row.kind, row.outcome, row.strict_deferred) == (
        "update_branch",
        "deferred",
        True,
    )
    assert row.strict_base == KEY
    assert row.detail == "yields the slot"
    assert row.lease_id is None
    assert result.released_records[0].update_heads == ()
    assert result.slot_record == {}


def test_strict_update_branch_deferred_default_detail_names_the_cap() -> None:
    result = _handle(
        plan=_plan(base_of={0: KEY}, deferred_updates={0: KEY}), results={}, cap=1
    )
    assert result.rows[0].detail == (
        f"strict base {KEY}: update-branch cap 1 per tick reached; the node picks it again next tick"
    )


def test_strict_update_held_behind_a_cause_fix_is_deferred_with_the_fix_named() -> None:
    """handler.py:1519-1530: a holding fix that has neither landed nor been gated goes first."""
    plan = _plan(
        base_of={0: KEY},
        held={0: KEY},
        deferred_updates={0: KEY},
        holding={KEY: ["omnimarket#9"]},
        fixes={"omnimarket#9": "cause lease"},
    )
    result = _handle(plan=plan, results={})
    assert result.rows[0].detail == (
        f"strict base {KEY}: cause fix omnimarket#9 goes first (cause lease)"
    )
    assert result.rows[0].outcome == "deferred"


def test_strict_update_released_when_every_holding_fix_is_gated() -> None:
    plan = _plan(
        base_of={0: KEY},
        held={0: KEY},
        deferred_updates={0: KEY},
        holding={KEY: ["omnimarket#9"]},
        fixes={"omnimarket#9": "cause lease"},
    )
    result = _handle(plan=plan, gated_fixes=["omnimarket#9"])
    assert result.turns == {0: "update_after_merges"}
    assert _cells(result) == [("update_branch", SUBJECT, "updated")]


def test_strict_merge_on_a_base_a_merge_already_moved_becomes_the_one_update() -> None:
    """handler.py:1535-1547: the next candidate behind a merged head is updated for the next tick."""
    actions = [
        {"kind": "merge", "subject": "OmniNode-ai/omnimarket#2", "head_sha": FRESH},
        {"kind": "merge", "subject": SUBJECT, "head_sha": HEAD},
    ]
    result = _handle(
        actions=actions,
        plan=_plan(base_of={0: KEY, 1: KEY}, order=[0, 1]),
        results={
            0: {"outcome": "merged", "detail": "squash"},
            1: {"outcome": "updated", "detail": "ok"},
        },
        records=[],
    )
    assert result.turns == {0: "merge", 1: "update_instead"}
    assert [(r.kind, r.outcome, r.strict_deferred) for r in result.rows] == [
        ("update_branch", "updated", True)
    ]
    assert result.rows[0].detail == f"strict base {KEY}: ok"


def test_strict_loose_base_defers_the_update_of_a_head_that_merges_as_it_is() -> None:
    """handler.py:1182 loose_updates: a base that requires no branch up to date needs no update of a passing head."""
    live = {
        "omnimarket#1": {
            "head": HEAD,
            "base": "dev",
            "rollup": "SUCCESS",
            "merge_state": "BLOCKED",
        }
    }
    result = _handle(
        plan=_plan(),
        live=live,
        strict_of={KEY: False},
        results={},
    )
    assert result.rows[0].outcome == "deferred"
    assert result.rows[0].detail == (
        f"base {KEY} requires no branch up to date: omnimarket#1 merges at its head once its checks pass (SUCCESS now), "
        "so no update"
    )
    assert result.released_records[0].update_heads == ()


def test_strict_loose_base_keeps_the_update_of_a_red_conflicting_or_unread_head() -> (
    None
):
    base = {"head": HEAD, "base": "dev", "rollup": "SUCCESS"}
    for live, strict_of in (
        ({"omnimarket#1": {**base, "rollup": "FAILURE"}}, {KEY: False}),
        ({"omnimarket#1": {**base, "mergeable": "CONFLICTING"}}, {KEY: False}),
        ({"omnimarket#1": base}, {KEY: True}),
        ({"omnimarket#1": base}, {}),
    ):
        result = _handle(plan=_plan(), live=live, strict_of=strict_of)
        assert result.rows[0].outcome == "updated"


def test_strict_behind_names_the_blocked_green_head_a_strict_base_has_left_behind() -> (
    None
):
    """handler.py:1213 read_strict_behind."""
    live = {
        "omnimarket#1": {
            "head": HEAD,
            "base": "dev",
            "rollup": "SUCCESS",
            "merge_state": "BLOCKED",
        },
        "omnimarket#2": {
            "head": FRESH,
            "base": "dev",
            "rollup": "SUCCESS",
            "merge_state": "BLOCKED",
        },
    }
    result = _handle(
        live=live,
        strict_of={KEY: True},
        tips={KEY: "c" * 40},
        contains_base={"omnimarket#1": False, "omnimarket#2": True},
    )
    assert result.strict_behind == {"omnimarket#1": HEAD}


def test_strict_slot_handler_is_a_pure_function_of_its_request() -> None:
    assert _handle() == _handle()


def test_strict_slot_record_is_written_to_the_store_the_container_provides() -> None:
    container = MagicMock()
    result = HandlerPrLandingStrictSlot(container).handle(_request())
    store = container.get_service.return_value
    store.write_slot_record.assert_called_once_with(result.slot_record)


def test_strict_slot_with_no_record_resolves_no_store() -> None:
    container = MagicMock()
    HandlerPrLandingStrictSlot(container).handle(
        _request(results={0: {"outcome": "skipped", "detail": "current"}})
    )
    container.get_service.assert_not_called()
