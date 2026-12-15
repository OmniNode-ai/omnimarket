# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing controller's act inventory (OMN-23393 AC1, the post-decision half; OMN-27594 cutover).

Every action family the controller performs after its decision is one row: the controller step that performs it, its
effect, how often the recorded ticks performed it, and whether an omnimarket node performs it. The recorded ticks are
the controller's own tick receipts; a kind they performed that no row covers fails, so the cutover cannot drop an
action the controller takes. Counts must match the rows, and every node a row names must exist.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
NODES = REPO / "src" / "omnimarket" / "nodes"
INVENTORY = REPO / "docs" / "reference" / "landing_controller_act_inventory.yaml"
RECORDED = REPO / "tests" / "fixtures" / "landing_act_inventory" / "recorded_ticks.json"
STATUSES = {"ported", "partial", "private_to_move", "to_build"}
EFFECTS = {
    "github_write",
    "worker_process",
    "ledger_write",
    "bus_publish",
    "linear_read",
    "local_state",
}


def _inventory() -> dict[str, object]:
    data = yaml.safe_load(INVENTORY.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _rows() -> list[dict[str, object]]:
    rows = _inventory()["rows"]
    assert isinstance(rows, list)
    return rows


def _recorded_kinds(row: dict[str, object]) -> list[str]:
    kinds = row.get("recorded_kinds") or [row["kind"]]
    assert isinstance(kinds, list)
    return [str(k) for k in kinds]


def _performed_by_kind() -> Counter[str]:
    recorded = json.loads(RECORDED.read_text(encoding="utf-8"))
    by_kind: Counter[str] = Counter()
    for key, count in recorded["performed"].items():
        by_kind[str(key).split(":", 1)[0]] += int(count)
    return by_kind


def test_landing_act_inventory_counts_match_rows() -> None:
    inventory = _inventory()
    rows = _rows()
    counts = inventory["counts"]
    assert isinstance(counts, dict)
    by_status = Counter(str(r["status"]) for r in rows)
    assert counts["families"] == len(rows)
    for status in STATUSES:
        assert counts[status] == by_status.get(status, 0), status
    assert set(by_status) <= STATUSES


def test_landing_act_inventory_rows_are_well_formed() -> None:
    seen: set[str] = set()
    for row in _rows():
        kind = str(row["kind"])
        assert kind not in seen, f"{kind} listed twice"
        seen.add(kind)
        assert row["effect"] in EFFECTS, kind
        assert str(row["controller_step"]).strip(), kind
        nodes = row["nodes"]
        assert isinstance(nodes, list)
        if row["status"] in {"ported", "partial"}:
            assert nodes, f"{kind} is {row['status']} but names no omnimarket node"
        if row["status"] != "ported":
            assert str(row["gap"]).strip(), (
                f"{kind} is {row['status']} but names no gap"
            )


def test_landing_act_inventory_nodes_exist() -> None:
    missing = [
        f"{row['kind']}: {node}"
        for row in _rows()
        for node in row["nodes"]  # type: ignore[attr-defined]
        if not (NODES / str(node)).is_dir()
    ]
    assert missing == []


def test_landing_act_inventory_covers_every_recorded_kind() -> None:
    """Falsifier: a kind the recorded controller ticks performed that no row covers."""
    covered: dict[str, str] = {}
    for row in _rows():
        for kind in _recorded_kinds(row):
            assert kind not in covered, (
                f"{kind} covered by {covered[kind]} and {row['kind']}"
            )
            covered[kind] = str(row["kind"])
    performed = _performed_by_kind()
    uncovered = sorted(set(performed) - set(covered))
    assert uncovered == []


def test_landing_act_inventory_recorded_counts_match_the_ticks() -> None:
    performed = _performed_by_kind()
    for row in _rows():
        expected = sum(performed.get(k, 0) for k in _recorded_kinds(row))
        assert row["recorded"] == expected, row["kind"]


PORTED_BY_STRICT_UNIT = {
    "update_branch": "node_pr_landing_strict_slot_effect",
    "rerun": "node_pr_landing_rerun_request_compute",
    "cascade_rerun": "node_pr_landing_cascade_rerun_plan_compute",
}


def test_landing_act_inventory_strict_unit_rows_read_ported_with_their_node() -> None:
    """OMN-27678 AC3: each covered action reads ported and names a node that exists in the node tree."""
    rows = {str(r["kind"]): r for r in _rows()}
    for kind, node in PORTED_BY_STRICT_UNIT.items():
        row = rows[kind]
        assert row["status"] == "ported", kind
        assert node in row["nodes"], f"{kind} does not name {node}"  # type: ignore[operator]
        assert (NODES / node / "contract.yaml").is_file(), f"{node} does not exist"
