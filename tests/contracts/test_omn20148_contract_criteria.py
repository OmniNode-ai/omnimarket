"""The OMN-20148 contract claims every live criterion at its live text.

The ticket carries AC1 to AC4. A contract that claims only AC4 leaves AC1 to AC3
as ADDED drift, which dod_verify refuses, so the contract claims all four, each
pinned to the hash of the ticket's own line.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-20148.yaml"
_LIVE_CRITERIA = (
    "## Acceptance criteria\n"
    "- [X] AC1: a new CLAIM without a worktree=<path>|none cell is refused by the ledger append, and one carrying it is accepted -- falsifier: uv run pytest tests/ledger/test_ledger_worktree_cell.py -k claim\n"
    "- [X] AC2: a TERMINAL with no worktree= cell is refused when the CLAIM it closes named a worktree, and accepted when that CLAIM said none -- falsifier: uv run pytest tests/ledger/test_ledger_worktree_cell.py -k terminal_cell\n"
    "- [X] AC3: a TERMINAL saying removed:<path> or pinned-removed:<path>@<archive> is refused while the path still exists and accepted after removal -- falsifier: uv run pytest tests/ledger/test_ledger_worktree_cell.py -k disposition\n"
    "- [X] AC4: onex-lane-closeout on a fixture clone archives and verifies before removing the tree, and keeps a tree that has a process inside it -- falsifier: uv run pytest tests/worktrees/test_lane_closeout.py\n"
)


def _document() -> dict[str, Any]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_the_live_criteria_drift_nowhere_from_the_contract() -> None:
    document = _document()
    pins = extract_criteria_pins(document, list(document["dod_evidence"]))
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-20148", _LIVE_CRITERIA)
    assert [(d.label, d.kind) for d in drift] == []


def test_no_binding_is_accepted_by_the_lane_that_proposed_it() -> None:
    """dod_verify refuses a binding its own author accepted (AC_BINDING_SELF_ACCEPTED)."""
    document = _document()
    self_accepted = [
        (item["id"], binding["label"])
        for item in document["dod_evidence"]
        for binding in item.get("ac_bindings", [])
        if binding["accepted_by"] == binding["proposed_by"]
    ]
    assert self_accepted == []
