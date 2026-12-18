# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A tracker row derives one queue line the queue door admits (OMN-27478).

Exemplar: tests/test_queue_backfill_compute.py. The recorded sample is a stalled worker
step whose ticket fact carries repo, fix_site and two criteria. The door check reused is
``queue_line_problems`` of the queue forwarder's brief-shape handler (``omni.nodes.node_dispatch_brief_shape_compute``, in the sibling registry clone that holds it); no rule of it is
copied here. It is loaded from the registry clone when that clone is present.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_queue_backfill_compute.handlers.handler_queue_backfill import (
    HandlerQueueBackfill,
)
from omnimarket.nodes.node_queue_backfill_compute.models.model_queue_backfill import (
    ModelQueueBackfillRequest,
)

pytestmark = pytest.mark.unit

READ_AT = "2026-12-17T14:56:59Z"
FIX_SITE = "omnimarket@dev:src/omnimarket/nodes/node_queue_backfill_compute/handlers/handler_queue_backfill.py"
CRITERIA = ["AC1: the line carries a read-at stamp", "AC2: the line names its site"]
DOOR_MODULE = "omni/nodes/node_dispatch_brief_shape_compute/handlers/handler_dispatch_brief_shape.py"
DOOR_REFUSALS = (
    "REFUSED READ-AT",
    "REFUSED SITE-UNDECLARED",
    "REFUSED CRITERIA-FIT",
)


def tracker_row(tid: str, **ticket_kw: Any) -> dict[str, Any]:
    return {
        "row_id": "R1",
        "label": "STALLED",
        "ticket": {"id": tid, "title": f"title {tid}", **ticket_kw},
        "next_step": "re-queue the worker step",
    }


def run(rows: list[dict[str, Any]]) -> Any:
    return HandlerQueueBackfill().handle(
        ModelQueueBackfillRequest(tracker_rows=rows, read_at=READ_AT)
    )


def sited_row() -> dict[str, Any]:
    return tracker_row(
        "OMN-5001", repo="omnimarket", fix_site=FIX_SITE, criteria=CRITERIA
    )


def test_tracker_row_with_a_site_yields_one_seven_column_line() -> None:
    result = run([sited_row()])
    assert len(result.lines) == 1
    cells = result.lines[0].tsv.split("\t")
    assert len(cells) == 7
    assert cells[0] == "q-tracker-omn-5001"
    assert cells[1] == "OMN-5001"
    assert cells[2] == "omnimarket"
    assert cells[3] == "lab"
    assert cells[4] == "-"
    assert cells[6] == "sonnet"
    brief = cells[5].split("\\n")
    assert f"Read at: {READ_AT}" in brief
    assert f"fix-site: {FIX_SITE}" in brief
    assert "ticket-criteria: OMN-5001" in brief
    start = brief.index("ticket-criteria: OMN-5001")
    assert brief[start + 1 :] == [f"> {c}" for c in CRITERIA] + ["proves: AC1, AC2"]
    assert "\n" not in result.lines[0].tsv


def test_tracker_row_without_a_site_yields_no_line_and_a_named_skip() -> None:
    result = run([tracker_row("OMN-5002", repo="omnimarket", criteria=CRITERIA)])
    assert result.lines == []
    assert [(s.ticket, s.reason) for s in result.skipped] == [
        ("OMN-5002", "NEEDS-SITE")
    ]


def load_door() -> Any | None:
    home = os.environ.get("OMNI_HOME")
    if not home:
        return None
    holders = sorted(Path(home).glob(f"*/src/{DOOR_MODULE}"))
    if not holders:
        return None
    src = holders[0].parents[len(Path(DOOR_MODULE).parts) - 1]
    sys.path.insert(0, str(src))
    try:
        return importlib.import_module(
            "omni.nodes.node_dispatch_brief_shape_compute.handlers.handler_dispatch_brief_shape"
        )
    finally:
        sys.path.remove(str(src))


def test_derived_line_passes_the_queue_door_check() -> None:
    line = run([sited_row()]).lines[0].tsv
    door = load_door()
    if door is None:
        # Where the registry clone is absent the shape of the brief is still asserted.
        assert "Read at: " in line
        assert "fix-site: " in line
        return
    problems = door.queue_line_problems(line.split("\t"))
    refused = [p for p in problems if p.startswith(DOOR_REFUSALS)]
    assert refused == [], problems
