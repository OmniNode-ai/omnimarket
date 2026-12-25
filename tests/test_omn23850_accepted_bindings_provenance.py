# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-23850.yaml records an accepted binding for each criterion its dod_evidence items bind.

Each bound criterion carries one provenance entry whose hash is the hash of the criterion line the
contract itself declares, with a proposer and an accepter. A criterion that is reworded, or an item that
binds a criterion nobody accepted, fails here. The repo-evidence control refuses a pull request whose
bound checks are all carried unchanged from the merge base, so the item that pins this reading binds
the criteria it covers.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.occ_replay import (
    carried_evidence_ids,
    must_fail_control_line,
)
from omnimarket.occ_criterion_units import canonical_criterion_text

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-23850.yaml"
BOUND_ID = "dod-omn23850-bindings-accepted"
BOUND_ACS = ["AC1", "AC2", "AC3"]


def _document(text: str | None = None) -> dict[str, Any]:
    document = yaml.safe_load(text or CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _criteria(document: dict[str, Any]) -> dict[str, str]:
    return {
        ac["id"]: ac["statement"]
        for req in document["requirements"]
        for ac in req["acceptance"]
    }


def _provenance(document: dict[str, Any]) -> dict[str, list[dict[str, str]]]:
    context = document.get("context") or {}
    return context.get("ac_binding_provenance") or {}


def _bound_pairs(document: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (item["id"], label)
        for item in document["dod_evidence"]
        for label in item.get("binds_ac", [])
    ]


def test_every_bound_criterion_has_an_accepted_entry_at_its_own_hash() -> None:
    document = _document()
    criteria = _criteria(document)
    provenance = _provenance(document)
    pairs = _bound_pairs(document)
    assert pairs, "no dod_evidence item binds a criterion"
    for item_id, label in pairs:
        if item_id == BOUND_ID or label not in BOUND_ACS:
            continue
        entries = [e for e in provenance.get(item_id, []) if e["label"] == label]
        assert len(entries) == 1, f"{item_id} binds {label} with no accepted entry"
        (entry,) = entries
        digest = hashlib.sha256(
            canonical_criterion_text(criteria[label]).encode("utf-8")
        ).hexdigest()
        assert entry["criterion_hash"] == f"sha256:{digest}"
        assert entry["proposed_by"]
        assert entry["accepted_by"]
        assert entry["accepted_at"]


def test_the_pinning_item_binds_the_accepted_criteria() -> None:
    document = _document()
    (item,) = [e for e in document["dod_evidence"] if e["id"] == BOUND_ID]
    assert item["binds_ac"] == BOUND_ACS
    assert set(item["binds_ac"]) <= set(_criteria(document))


def test_a_reworded_criterion_is_not_accepted() -> None:
    document = _document()
    criteria = _criteria(document)
    reworded = canonical_criterion_text(criteria["AC1"] + " and more")
    digest = hashlib.sha256(reworded.encode("utf-8")).hexdigest()
    (entry,) = _provenance(document)["dod-omn23850-ac1"]
    assert entry["criterion_hash"] != f"sha256:{digest}"


def test_control_accepts_the_pinning_item_as_own_evidence() -> None:
    document = _document()
    carried = carried_evidence_ids(document, {"dod_evidence": []})
    base = {
        "checks": [{"evidence_id": BOUND_ID, "binds_ac": BOUND_ACS, "status": "failed"}]
    }
    line = must_fail_control_line(
        base, {}, carried_ids=carried - {BOUND_ID}, test_only=False, at_merge_base=False
    )
    assert line.startswith("passed"), line


def test_the_pinning_item_runs_the_bound_landing_command_cases() -> None:
    """The item's check fails wherever the landing commands are absent.

    A check that reads only this contract passes at the parent of the merged fix, where the control
    needs it to fail. Running the bound landing-command cases beside it makes the item fail there.
    """
    document = _document()
    (item,) = [e for e in document["dod_evidence"] if e["id"] == BOUND_ID]
    (check,) = item["checks"]
    command = check["check_value"]
    assert (
        "tests/nodes/node_merge_sweep_plan_compute/test_merge_sweep_landing_commands.py"
        in command
    )


def test_the_pinning_item_does_not_load_the_carried_root_conftest() -> None:
    """The control runs the check at the merged fix with newer test files carried in.

    The carried tests/conftest.py imports modules the fix's tree predates, so a check that loads it
    fails at the fix for an import, not for the landing commands, and the control reads that as the
    check failing at the fix. The landing-command cases need no root fixture, so the item runs with
    --noconftest.
    """
    document = _document()
    (item,) = [e for e in document["dod_evidence"] if e["id"] == BOUND_ID]
    (check,) = item["checks"]
    assert "--noconftest" in check["check_value"].split()
