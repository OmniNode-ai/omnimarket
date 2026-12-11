# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ledger_seq backfill assigns history in file order and a rerun assigns the same numbers."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_files import (
    read_ledger_history,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
    plan_history_import,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_seq_backfill import (
    plan_seq_backfill,
)

from .ledger_history_fixture import two_day_ledger

pytestmark = pytest.mark.unit


def _file_order(tmp_path: Path) -> list[str]:
    live = two_day_ledger(tmp_path).write()
    plan = plan_history_import(read_ledger_history(live, live.parent / "archive"))
    return [row.row_id for row in plan.rows]


def test_seq_backfill_idempotent_assigns_file_order_from_one(tmp_path: Path) -> None:
    order = _file_order(tmp_path)
    assert len(order) > 2
    plan = plan_seq_backfill(order, {})
    assert [plan[row_id] for row_id in order] == list(range(1, len(order) + 1))


def test_seq_backfill_idempotent_rerun_assigns_the_same_numbers(tmp_path: Path) -> None:
    order = _file_order(tmp_path)
    first = plan_seq_backfill(order, {})
    # Rerun after the first plan was applied: nothing is missing, nothing moves.
    assert plan_seq_backfill(order, dict(first)) == {}
    # Rerun after a partial apply (a crash midway): the rest get the numbers the first run gave.
    half = len(order) // 2
    partial = {row_id: first[row_id] for row_id in order[:half]}
    rest = plan_seq_backfill(order, partial)
    assert {**partial, **rest} == first
    # A hole in the middle fills with the number it would have had.
    held = {row_id: seq for row_id, seq in first.items() if row_id != order[1]}
    assert plan_seq_backfill(order, held) == {order[1]: first[order[1]]}
