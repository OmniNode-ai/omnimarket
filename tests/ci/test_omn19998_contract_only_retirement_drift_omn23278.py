# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23278: the OMN-19998 labels the live ticket deleted are retired whole.

The live OMN-19998 ticket carries AC1 to AC3. ``contracts/OMN-19998.yaml`` still
declared and bound 34 further labels (AC4 to AC17 and AC132 to AC151), so the
criteria-drift comparison reported each as deleted and refused every hand-off that
cites the ticket. The labels are retired the way the OMN-17427 contract-only batches
retire theirs: one carrier item withdraws the claim of every item that binds a
deleted label, and no requirement declares one any more.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT = REPO_ROOT / "contracts" / "OMN-19998.yaml"
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
CARRIER_ID = "dod-omn-19998-criteria-drift-retirement"
MAX_LABELS_PER_BATCH = 40
# The window of ``Repo Evidence Dependency``: 2580 seconds, never changed here.
EVIDENCE_WINDOW_LINE = "deadline=2580"
LIVE_LABELS: frozenset[str] = frozenset({"AC1", "AC2", "AC3"})

LABELS: tuple[str, ...] = (
    *(f"AC{n}" for n in range(4, 18)),
    *(f"AC{n}" for n in range(132, 152)),
)


def drift_problems(
    contract: Mapping[str, Any], live: frozenset[str] = LIVE_LABELS
) -> list[str]:
    """Every deleted label the contract still holds, empty when the drift comparison reads none."""
    items = contract.get("dod_evidence") or []
    carrier = next((i for i in items if i.get("id") == CARRIER_ID), None)
    entries = (carrier or {}).get("supersedes_ac_binding") or []
    retired = {
        (str(e.get("item")), str(e.get("label")))
        for e in entries
        if e.get("reason_kind") == "no_longer_applicable"
    }
    problems: list[str] = []
    if carrier is None:
        problems.append(f"no carrier item {CARRIER_ID}")
    declared = {
        str(entry["id"])
        for requirement in contract.get("requirements") or []
        for entry in requirement.get("acceptance") or []
    }
    problems += [
        f"deleted label still declared: {label}"
        for label in sorted(declared)
        if label not in live
    ]
    problems += [
        f"{item.get('id')} {label} not retired"
        for item in items
        if item.get("id") != CARRIER_ID
        for label in item.get("binds_ac") or []
        if label not in live and (str(item.get("id")), str(label)) not in retired
    ]
    problems += [
        f"carrier retires a live label: {e.get('label')}"
        for e in entries
        if e.get("label") in live
    ]
    return problems


def _contract() -> dict[str, Any]:
    return yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))


def _synthetic(
    *, carrier: bool, declared: tuple[str, ...], entries: tuple[tuple[str, str], ...]
) -> dict[str, Any]:
    contract: dict[str, Any] = {
        "requirements": [{"id": "r", "acceptance": [{"id": x} for x in declared]}],
        "dod_evidence": [{"id": "target", "binds_ac": [LABELS[0], "AC1"]}],
    }
    if carrier:
        contract["dod_evidence"].append(
            {
                "id": CARRIER_ID,
                "supersedes_ac_binding": [
                    {"item": i, "label": x, "reason_kind": "no_longer_applicable"}
                    for i, x in entries
                ],
            }
        )
    return contract


def test_drift_detector_reads_a_declared_deleted_label() -> None:
    """Named injected break: a deleted label is still declared by a requirement."""
    contract = _synthetic(
        carrier=True, declared=(LABELS[0],), entries=(("target", LABELS[0]),)
    )
    assert any("still declared" in p for p in drift_problems(contract))


def test_drift_detector_reads_an_unretired_claim() -> None:
    """Named injected break: an item still binds a deleted label with no retirement."""
    contract = _synthetic(carrier=True, declared=(), entries=())
    assert any("not retired" in p for p in drift_problems(contract))


def test_drift_detector_reads_a_live_label_retired() -> None:
    """Named injected break: the carrier retires a label the live ticket carries."""
    contract = _synthetic(
        carrier=True,
        declared=(),
        entries=(("target", LABELS[0]), ("target", "AC1")),
    )
    assert any("live label" in p for p in drift_problems(contract))


def test_drift_detector_reads_a_missing_carrier() -> None:
    """Named injected break: no carrier item exists."""
    contract = _synthetic(carrier=False, declared=(), entries=())
    assert any("no carrier item" in p for p in drift_problems(contract))


def test_drift_detector_passes_a_retired_contract() -> None:
    """Positive control: a carrier retiring the one deleted label reads clean."""
    contract = _synthetic(
        carrier=True, declared=("AC1",), entries=(("target", LABELS[0]),)
    )
    assert drift_problems(contract) == []


def test_batch_holds_at_most_forty_labels() -> None:
    assert len(LABELS) == len(set(LABELS))
    assert len(LABELS) <= MAX_LABELS_PER_BATCH


def test_omn19998_contract_reports_no_deleted_label() -> None:
    """Fails at a tree without the retirement: the 34 labels are still declared and bound."""
    assert drift_problems(_contract()) == []


def test_omn19998_carrier_retires_exactly_the_deleted_labels() -> None:
    entries = {
        e["label"]
        for item in _contract()["dod_evidence"]
        if item.get("id") == CARRIER_ID
        for e in item["supersedes_ac_binding"]
    }
    assert entries == set(LABELS)


def test_omn19998_carrier_runs_no_check_a_retired_item_runs() -> None:
    items = _contract()["dod_evidence"]
    by_id = {str(item.get("id")): item for item in items}
    carrier = by_id[CARRIER_ID]

    def key(check: Mapping[str, Any]) -> tuple[Any, Any, Any]:
        return (check.get("check_type"), check.get("check_value"), check.get("cwd"))

    own = {key(c) for c in carrier.get("checks") or []}
    repeated = [
        f"{CARRIER_ID} repeats {entry.get('item')}"
        for entry in carrier.get("supersedes_ac_binding") or []
        for c in by_id.get(str(entry.get("item")), {}).get("checks") or []
        if key(c) in own
    ]
    assert not repeated, repeated[:3]


def test_omn19998_evidence_window_bound_is_unchanged() -> None:
    assert EVIDENCE_WINDOW_LINE in CI_WORKFLOW.read_text(encoding="utf-8")
