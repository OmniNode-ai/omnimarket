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


def _row_nodes(row: dict[str, object]) -> list[object]:
    nodes = row["nodes"]
    assert isinstance(nodes, list)
    return nodes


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


def _uncovered_kinds(
    performed: Counter[str], rows: list[dict[str, object]]
) -> list[str]:
    """The performed kinds that no row covers."""
    covered = {kind for row in rows for kind in _recorded_kinds(row)}
    return sorted(set(performed) - covered)


def _count_mismatches(
    performed: Counter[str], rows: list[dict[str, object]]
) -> list[str]:
    """The kind of each row whose recorded count differs from the ticks."""
    return [
        str(row["kind"])
        for row in rows
        if row["recorded"] != sum(performed.get(k, 0) for k in _recorded_kinds(row))
    ]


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
        for node in _row_nodes(row)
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
    assert _uncovered_kinds(_performed_by_kind(), _rows()) == []


def test_landing_act_inventory_recorded_counts_match_the_ticks() -> None:
    assert _count_mismatches(_performed_by_kind(), _rows()) == []


def test_a_dropped_row_leaves_a_recorded_kind_uncovered() -> None:
    """Known bad: without the merge row, the merges the ticks performed are uncovered."""
    rows = [row for row in _rows() if row["kind"] != "merge"]
    assert _uncovered_kinds(_performed_by_kind(), rows) == ["merge"]


def test_a_changed_recorded_count_is_reported() -> None:
    """Known bad: a row one off from the recorded ticks is named."""
    rows = [
        {**row, "recorded": int(str(row["recorded"])) + 1}
        if row["kind"] == "merge"
        else row
        for row in _rows()
    ]
    assert _count_mismatches(_performed_by_kind(), rows) == ["merge"]


def test_the_contract_heal_row_is_ported_by_its_node() -> None:
    (row,) = [r for r in _rows() if r["kind"] == "contract_heal"]
    assert row["status"] == "ported"
    assert row["nodes"] == ["node_pr_landing_heal_effect"]
    assert (NODES / "node_pr_landing_heal_effect" / "contract.yaml").is_file()


QUEUE_ROWS = {
    "queue_jump": "node_pr_landing_queue_plan_compute",
    "red_base_dequeue": "node_pr_landing_queue_plan_compute",
    "green_requeue": "node_landing_green_requeue_compute",
}


def test_landing_act_inventory_queue_rows_are_ported_with_their_node() -> None:
    rows = {str(r["kind"]): r for r in _rows()}
    for kind, node in QUEUE_ROWS.items():
        assert rows[kind]["status"] == "ported", kind
        assert node in rows[kind]["nodes"], kind
        assert (NODES / node).is_dir(), node


GHOPS_KINDS = (
    "close_superseded",
    "cancelled_rerun",
    "retarget",
    "stale_rerun",
    "stale_copy_rerun",
    "companion_close",
    "escalation_author_notified",
)


def test_the_post_decision_github_writes_read_ported_with_the_effect_node() -> None:
    """OMN-27675: each covered row is ported and names the GitHub landing effect that performs it."""
    rows = {str(r["kind"]): r for r in _rows()}
    for kind in GHOPS_KINDS:
        assert rows[kind]["status"] == "ported", kind
        assert "node_pr_landing_github_effect" in _row_nodes(rows[kind]), kind


def test_the_escalation_rows_are_ported_with_the_escalation_plan_node() -> None:
    """Falsifier (OMN-27686 AC3): a covered escalation row that is not ported with its node."""
    ported = {str(r["kind"]): r["nodes"] for r in _rows() if r["status"] == "ported"}
    for kind in (
        "escalation_decide",
        "escalation_triage",
        "escalation_conflict",
        "escalation_superseded",
        "cause_refused",
    ):
        assert ported.get(kind) == ["node_pr_landing_escalation_plan_compute"], kind


def test_the_tick_state_row_is_ported_with_the_bus_tick_node() -> None:
    """Falsifier (OMN-27691 AC3): the tick_state row that is not ported with its node."""
    rows = {str(r["kind"]): r for r in _rows()}
    assert rows["tick_state"]["status"] == "ported"
    assert "node_pr_landing_bus_tick_effect" in _row_nodes(rows["tick_state"])
    assert (NODES / "node_pr_landing_bus_tick_effect").is_dir()


def test_landing_act_inventory_superseded_run_sweep_is_ported_with_its_node() -> None:
    """OMN-27690: the sweep row reads ported and names the node that performs it."""
    row = next(r for r in _rows() if r["kind"] == "superseded_run_sweep")
    assert row["status"] == "ported"
    assert "node_superseded_run_sweep_effect" in _row_nodes(row)
    assert (NODES / "node_superseded_run_sweep_effect" / "contract.yaml").is_file()


def test_lab_spawn_row_is_ported_by_the_lab_prover_node() -> None:
    """OMN-27689: the lab prover start and reap is performed by a node, and the node exists."""
    row = next(r for r in _rows() if r["kind"] == "lab_spawn")
    assert row["status"] == "ported"
    assert "node_pr_landing_lab_prover_effect" in _row_nodes(row)
    assert (NODES / "node_pr_landing_lab_prover_effect" / "contract.yaml").is_file()


def test_landing_act_inventory_judge_touch_and_hostile_report_are_ported() -> None:
    """OMN-27688: the two rows read ported with their node names (the node-exists test above fails on a missing node)."""
    rows = {str(r["kind"]): r for r in _rows()}
    assert rows["judge_touch"]["status"] == "ported"
    assert rows["judge_touch"]["nodes"] == ["node_pr_landing_judge_touch_effect"]
    assert rows["hostile_report"]["status"] == "ported"
    assert sorted(rows["hostile_report"]["nodes"]) == [
        "node_landing_hostile_report_effect",
        "node_landing_hostile_review_compute",
        "node_landing_hostile_verdict_effect",
    ]


def test_the_worker_start_and_rebuild_rows_are_ported_with_the_lease_node() -> None:
    """OMN-27680 AC3: each covered row reads ported and names the node that performs it."""
    rows = {str(r["kind"]): r for r in _rows()}
    for kind in ("dispatch_worker", "companion_rebuild"):
        assert rows[kind]["status"] == "ported", kind
        assert "node_pr_landing_worker_lease_effect" in _row_nodes(rows[kind]), kind
    assert (NODES / "node_pr_landing_worker_lease_effect").is_dir()


def test_the_ledger_write_rows_are_ported_with_the_ledger_relay_node() -> None:
    """Falsifier (OMN-27687 AC3): a covered ledger-write row not ported with its node."""
    rows = {str(r["kind"]): r for r in _rows()}
    for kind in (
        "escalation_lane_requested",
        "escalation_gate_reported",
        "escalate_operator",
        "parent_msg",
    ):
        assert rows[kind]["status"] == "ported", kind
        assert rows[kind]["nodes"] == ["node_pr_landing_ledger_relay_effect"], kind
    assert rows["parent_msg"]["recorded"] == 196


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
        assert node in row["nodes"], f"{kind} does not name {node}"
        assert (NODES / node / "contract.yaml").is_file(), f"{node} does not exist"


def test_the_criteria_drift_row_is_ported_with_the_criteria_hold_node() -> None:
    """Falsifier (OMN-27677 AC3): the criteria_drift row that is not ported with its node."""
    row = next(r for r in _rows() if r["kind"] == "criteria_drift")
    assert row["status"] == "ported"
    assert _row_nodes(row) == ["node_pr_landing_criteria_hold_compute"]
    assert (NODES / "node_pr_landing_criteria_hold_compute").is_dir()


def test_release_and_discard_result_are_ported_to_the_worker_release_node() -> None:
    """OMN-27682: both rows read ported with the node's name; the node must exist."""
    rows = {str(r["kind"]): r for r in _rows()}
    for kind in ("release", "discard_result"):
        assert rows[kind]["status"] == "ported", kind
        assert rows[kind]["nodes"] == ["node_pr_landing_worker_release_effect"], kind
    assert (NODES / "node_pr_landing_worker_release_effect" / "contract.yaml").is_file()
