# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Binding check on the active-work tracker rows."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.models.active_work_binding.model_active_work_binding_request import (
    ModelActiveWorkBindingRequest,
)
from omnimarket.models.active_work_binding.model_active_work_row import (
    ModelActiveWorkRow,
)
from omnimarket.nodes.node_active_work_binding_compute.handlers.handler_active_work_binding import (
    HandlerActiveWorkBinding,
    parse_tracker_rows,
)

pytestmark = pytest.mark.unit

_FIXTURE = Path(__file__).parent / "fixtures" / "active_work_rows_2026-12-16.md"

_CLAIM_LINES = frozenset({"q-gprunnerpool-0020c"})
_TICKET_CRITERIA = {
    "OMN-26808": "AC1 AC2 unproven",
    "OMN-20689": "host drift",
    "OMN-26826": "scheduled dev test",
}


def test_recorded_rows_unbound() -> None:
    """Parse the fixture and verify the expected unbound/bound split."""
    text = _FIXTURE.read_text()
    rows = parse_tracker_rows(text)
    request = ModelActiveWorkBindingRequest(
        rows=rows,
        claim_lines=_CLAIM_LINES,
        open_prs=frozenset(),
        ticket_criteria=_TICKET_CRITERIA,
    )
    result = HandlerActiveWorkBinding().handle(request)

    unbound_ids = [u.row_id for u in result.unbound]
    assert unbound_ids == ["A77", "A78", "A127", "A166", "A170", "A198", "A217"]

    bound_ids = [b.row_id for b in result.bound]
    assert bound_ids == ["A161"]

    assert result.exit_code == 1


def test_bound_kinds_pass() -> None:
    """Each binding mechanism produces a bound row with a non-empty bound_by."""
    rows = (
        ModelActiveWorkRow(
            row_id="B1",
            state="DONE",
            tickets="OMN-10000",
            next_step="ship it",
        ),
        ModelActiveWorkRow(
            row_id="B2",
            state="STANDING",
            tickets="OMN-10001",
            next_step="monitor",
        ),
        ModelActiveWorkRow(
            row_id="B3",
            state="STALLED",
            tickets="OMN-10002",
            next_step="ask @reviewer-a to review the migration plan",
        ),
        ModelActiveWorkRow(
            row_id="B4",
            state="STALLED",
            tickets="OMN-10003",
            next_step="merge q-gprunnerpool-0020c into main",
        ),
        ModelActiveWorkRow(
            row_id="B5",
            state="STALLED",
            tickets="OMN-10004",
            next_step="land omnimarket#9999",
        ),
        ModelActiveWorkRow(
            row_id="B6",
            state="STALLED",
            tickets="OMN-10005",
            next_step="run the scheduled dev test suite",
        ),
    )
    request = ModelActiveWorkBindingRequest(
        rows=rows,
        claim_lines=frozenset({"q-gprunnerpool-0020c"}),
        open_prs=frozenset({"omnimarket#9999"}),
        ticket_criteria={"OMN-10005": "run the scheduled dev test suite"},
    )
    result = HandlerActiveWorkBinding().handle(request)

    assert len(result.unbound) == 0
    assert len(result.bound) == 6
    for bound in result.bound:
        assert bound.bound_by, f"Row {bound.row_id} has empty bound_by"

    assert result.exit_code == 0


def test_exit_code_lists_rows(tmp_path: Path) -> None:
    """CLI exits 1 with unbound rows listed, then exits 0 when all are bound."""
    tracker = tmp_path / "tracker.md"
    tracker.write_text(
        "| id | kind | title | operator-ask times | tickets | PR state | owner reading | state | next step | checked | keys |\n"
        "|---|---|---|---|---|---|---|---|---|---|\n"
        "| C1 | change | title c1 | 10:00Z | OMN-30001 | none | lane ended partial | STALLED | fix the flaky test | 10:00Z | kc1 |\n"
        "| C2 | change | title c2 | 11:00Z | OMN-30002 | none | lane ended partial | STALLED | update the docs | 11:00Z | kc2 |\n"
        "| C3 | change | title c3 | 12:00Z | OMN-30003 | none | lane ended partial | STALLED | ask @reviewer-b to verify | 12:00Z | kc3 |\n"
        "| C4 | change | title c4 | 13:00Z | OMN-30004 | none | lane ended partial | STALLED | merge q-gprunnerpool-0020c | 13:00Z | kc4 |\n"
        "| C5 | change | title c5 | 14:00Z | OMN-30005 | none | lane ended partial | STALLED | land omnimarket#5555 | 14:00Z | kc5 |\n"
        "| C6 | change | title c6 | 15:00Z | OMN-30006 | none | lane ended partial | STALLED | run the scheduled dev test suite | 15:00Z | kc6 |\n"
        "| C7 | change | title c7 | 16:00Z | OMN-30007 | none | lane ended partial | STALLED | clean up temp files | 16:00Z | kc7 |\n"
    )

    claims = tmp_path / "claims.txt"
    claims.write_text("q-gprunnerpool-0020c\n")

    open_prs = tmp_path / "open_prs.txt"
    open_prs.write_text("omnimarket#5555\n")

    criteria = tmp_path / "criteria.json"
    criteria.write_text(json.dumps({"OMN-30006": "run the scheduled dev test suite"}))

    # First run: C1, C2, C7 are unbound (no binding match)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_active_work_binding_compute.runtime_active_work_binding",
            "--tracker",
            str(tracker),
            "--claims",
            str(claims),
            "--open-prs",
            str(open_prs),
            "--ticket-criteria",
            str(criteria),
        ],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1
    lines = result.stdout.strip().splitlines()
    assert len(lines) == 3
    assert lines[0].startswith("C1 |")
    assert "fix the flaky test" in lines[0]
    assert lines[1].startswith("C2 |")
    assert "update the docs" in lines[1]
    assert lines[2].startswith("C7 |")
    assert "clean up temp files" in lines[2]

    # Second run: all rows bound via DONE/STANDING states
    tracker_bound = tmp_path / "tracker_bound.md"
    tracker_bound.write_text(
        "| id | kind | title | operator-ask times | tickets | PR state | owner reading | state | next step | checked | keys |\n"
        "|---|---|---|---|---|---|---|---|---|---|\n"
        "| C1 | change | title c1 | 10:00Z | OMN-30001 | none | lane ended merged | DONE | fix the flaky test | 10:00Z | kc1 |\n"
        "| C2 | change | title c2 | 11:00Z | OMN-30002 | none | lane ended merged | STANDING | update the docs | 11:00Z | kc2 |\n"
        "| C3 | change | title c3 | 12:00Z | OMN-30003 | none | lane ended partial | STALLED | ask @reviewer-b to verify | 12:00Z | kc3 |\n"
        "| C4 | change | title c4 | 13:00Z | OMN-30004 | none | lane ended partial | STALLED | merge q-gprunnerpool-0020c | 13:00Z | kc4 |\n"
        "| C5 | change | title c5 | 14:00Z | OMN-30005 | none | lane ended partial | STALLED | land omnimarket#5555 | 14:00Z | kc5 |\n"
        "| C6 | change | title c6 | 15:00Z | OMN-30006 | none | lane ended partial | STALLED | run the scheduled dev test suite | 15:00Z | kc6 |\n"
        "| C7 | change | title c7 | 16:00Z | OMN-30007 | none | lane ended merged | DONE | clean up temp files | 16:00Z | kc7 |\n"
    )

    result2 = subprocess.run(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_active_work_binding_compute.runtime_active_work_binding",
            "--tracker",
            str(tracker_bound),
            "--claims",
            str(claims),
            "--open-prs",
            str(open_prs),
            "--ticket-criteria",
            str(criteria),
        ],
        capture_output=True,
        text=True,
    )
    assert result2.returncode == 0
    assert result2.stdout.strip() == ""


def test_terminal_topics_declared_in_contract() -> None:
    """The contract's success and failure terminals are the ones the runtime publishes."""
    import yaml

    contract_path = (
        Path(__file__).resolve().parents[3]
        / "src/omnimarket/nodes/node_active_work_binding_compute/contract.yaml"
    )
    contract = yaml.safe_load(contract_path.read_text())
    terminals = contract["runtime_dispatch"]["terminal_events"]
    assert (
        terminals["success"]
        == "onex.evt.omnimarket.active-work-binding-check-completed.v1"
    )
    assert (
        terminals["failure"]
        == "onex.evt.omnimarket.active-work-binding-check-failed.v1"
    )
