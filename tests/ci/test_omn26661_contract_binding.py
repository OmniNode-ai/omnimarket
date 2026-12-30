# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26661: contracts/OMN-26661.yaml binds every criterion to a hosted-runnable item.

The stopped-run table is committed; the control proof and the rerun results are not
delivered yet, so the items that read them run in the local Done gate and carry no
binds_ac (the hosted verifier refuses a local_done_gate item that binds a
criterion). Each criterion is bound to a hosted test_passes item; AC1, AC4 and AC5 are
bound to the reducer readings in test_limit_stop_instruments.py, which fail at the merge
base (a bound test that also passes there is refused as always-pass). The local items
stay failing until the documents exist.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-26661.yaml"
CRITERIA = ("AC1", "AC2", "AC3", "AC4", "AC5")
DELIVERED_DOCUMENTS = ("docs/evals/code-harness/stopped-run-table.md",)
UNDELIVERED_DOCUMENTS = (
    "docs/evals/code-harness/control-proof.md",
    "docs/evals/code-harness/rerun-results.md",
)
LOCAL_DOCUMENTS = DELIVERED_DOCUMENTS + UNDELIVERED_DOCUMENTS


def _items(contract: dict[str, Any]) -> list[dict[str, Any]]:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    return items


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-26661.yaml must be a mapping"
    return loaded


def _is_local_binding(item: dict[str, Any]) -> bool:
    return bool(
        item.get("execution_scope") == "local_done_gate" and item.get("binds_ac")
    )


def test_contract_declares_all_five_criteria() -> None:
    contract = _load()
    declared = {
        acceptance["id"]
        for requirement in contract["requirements"]
        for acceptance in requirement["acceptance"]
    }
    assert declared == set(CRITERIA)


def test_no_local_done_gate_item_binds_a_criterion() -> None:
    offenders = [item["id"] for item in _items(_load()) if _is_local_binding(item)]
    assert offenders == []


def test_every_criterion_is_bound_by_an_item_the_hosted_verifier_accepts() -> None:
    bound = {
        label
        for item in _items(_load())
        if not _is_local_binding(item)
        for label in item.get("binds_ac", [])
    }
    assert bound == set(CRITERIA)


def test_a_local_done_gate_binding_is_detected() -> None:
    contract = _load()
    local = next(
        i for i in _items(contract) if i.get("execution_scope") == "local_done_gate"
    )
    local["binds_ac"] = ["AC1"]
    assert [i["id"] for i in _items(contract) if _is_local_binding(i)] == [local["id"]]


def test_undelivered_criteria_keep_a_failing_local_gate_item() -> None:
    commands = [
        check["check_value"]
        for item in _items(_load())
        if item.get("execution_scope") == "local_done_gate"
        for check in item["checks"]
    ]
    for document in LOCAL_DOCUMENTS:
        assert f"test -s {document}" in commands
    for document in DELIVERED_DOCUMENTS:
        assert (REPO_ROOT / document).stat().st_size > 0
    for document in UNDELIVERED_DOCUMENTS:
        assert not (REPO_ROOT / document).exists()


def test_test_passes_checks_use_a_test_file_that_exists() -> None:
    for item in _items(_load()):
        for check in item["checks"]:
            if check["check_type"] != "test_passes":
                continue
            parts = shlex.split(check["check_value"])
            path = next(p for p in parts if p.startswith("tests/"))
            assert (REPO_ROOT / path.split("::")[0]).is_file()
