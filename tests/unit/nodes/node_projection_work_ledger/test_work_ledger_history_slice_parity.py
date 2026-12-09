# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The history import in slices and resumable chunks, with count and hash parity against the file (OMN-17427, L3)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_files import (
    read_ledger_history,
)
from omnimarket.nodes.node_projection_work_ledger.handlers.work_ledger_history_import import (
    chunk_plan,
    compare_parity,
    file_parity_digest,
    plan_history_import,
    slice_plan,
)
from omnimarket.nodes.node_projection_work_ledger.models.model_work_ledger_history import (
    ModelHistoryImportPlan,
)

from .ledger_history_fixture import two_day_ledger

pytestmark = pytest.mark.unit


def _plan(tmp_path: Path) -> ModelHistoryImportPlan:
    live = two_day_ledger(tmp_path).write()
    return plan_history_import(read_ledger_history(live, live.parent / "archive"))


def test_slice_keeps_the_whole_history_ordinals_and_only_its_window(
    tmp_path: Path,
) -> None:
    plan = _plan(tmp_path)
    start = plan.rows[5].row_ts
    stop = plan.rows[12].row_ts
    part = slice_plan(plan, start, stop)

    wanted = [r for r in plan.rows if start <= r.row_ts < stop]
    assert wanted
    assert part.rows == tuple(wanted)
    assert [r.legacy_ordinal for r in part.rows] == [r.legacy_ordinal for r in wanted]
    ids = {r.row_id for r in part.rows}
    assert {c.row_id for c in part.citations} <= ids
    assert part.ledger_id == plan.ledger_id


def test_slice_of_an_empty_window_has_no_rows(tmp_path: Path) -> None:
    plan = _plan(tmp_path)
    far = plan.rows[-1].row_ts + timedelta(days=400)
    part = slice_plan(plan, far, far + timedelta(days=1))
    assert part.rows == ()
    assert file_parity_digest(part).count == 0


def test_file_digest_is_count_and_sha256_of_ordinal_id_text_in_file_order(
    tmp_path: Path,
) -> None:
    plan = _plan(tmp_path)
    digest = file_parity_digest(plan)
    h = hashlib.sha256()
    for r in plan.rows:
        h.update(f"{r.legacy_ordinal}\t{r.row_id}\t{r.raw_row}\n".encode())
    assert digest.count == len(plan.rows)
    assert digest.sha256 == h.hexdigest()


def test_compare_parity_names_missing_and_text_and_ordinal_differences(
    tmp_path: Path,
) -> None:
    plan = _plan(tmp_path)
    stored = {r.row_id: (r.legacy_ordinal, r.raw_row) for r in plan.rows}
    assert compare_parity(plan, stored).exact

    gone = plan.rows[3].row_id
    changed = plan.rows[4].row_id
    moved = plan.rows[6].row_id
    broken = dict(stored)
    del broken[gone]
    broken[changed] = (broken[changed][0], broken[changed][1] + "x")
    broken[moved] = (999, broken[moved][1])
    result = compare_parity(plan, broken)
    assert not result.exact
    assert result.missing == (gone,)
    assert result.text_differs == (changed,)
    assert result.ordinal_differs == (moved,)
    assert result.file.count == len(plan.rows)
    assert result.database.count == len(plan.rows) - 1


def test_chunks_cover_the_plan_once_in_order_and_carry_their_own_citations(
    tmp_path: Path,
) -> None:
    plan = _plan(tmp_path)
    parts = chunk_plan(plan, 7)
    assert [r for p in parts for r in p.rows] == list(plan.rows)
    assert all(0 < len(p.rows) <= 7 for p in parts)
    keyed = sorted(
        (c.file_key, c.generation, c.line_no) for p in parts for c in p.citations
    )
    assert keyed == sorted(
        (c.file_key, c.generation, c.line_no) for c in plan.citations
    )
    for p in parts:
        assert {c.row_id for c in p.citations} <= {r.row_id for r in p.rows}
