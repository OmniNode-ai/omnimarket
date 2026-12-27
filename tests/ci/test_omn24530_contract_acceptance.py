# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-24530: contracts/OMN-24530.yaml carries an accepted binding for AC1.

The accepted record under context.ac_binding_provenance is keyed to a
dod_evidence item this change adds, so the verifier does not read it as an item
carried unchanged. The record pins the sha256 of the AC1 statement (whitespace
normalised), so a change to the criterion's line leaves it stale. These tests
read the contract the way the acceptance gate does.
"""

from __future__ import annotations

import hashlib
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.unit.nodes.node_host_reading_effect import (
    test_join_j2_receipt_detail_omn24036 as j2_receipt_detail,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-24530.yaml"
ACCEPTED_ITEM_ID = "dod-omn24530-ac1-accepted-20261205t1545z"


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-24530.yaml must be a mapping"
    return loaded


def _statement(contract: dict[str, Any], label: str) -> str:
    for requirement in contract["requirements"]:
        for acceptance in requirement["acceptance"]:
            if acceptance["id"] == label:
                return str(acceptance["statement"])
    raise AssertionError(f"{label} is not declared")


def _criterion_hash(statement: str) -> str:
    return hashlib.sha256(" ".join(statement.split()).encode("utf-8")).hexdigest()


def test_accepted_item_binds_ac1_to_a_test_passes_check() -> None:
    items = {item["id"]: item for item in _load()["dod_evidence"]}
    item = items[ACCEPTED_ITEM_ID]
    assert item["binds_ac"] == ["AC1"]
    commands = [check["check_value"] for check in item["checks"]]
    assert commands == [
        "uv run pytest tests/ci/test_omn24530_contract_acceptance.py -q --no-cov"
    ]


def test_ac1_has_an_accepted_binding_pinned_to_its_statement() -> None:
    contract = _load()
    records = contract["context"]["ac_binding_provenance"][ACCEPTED_ITEM_ID]
    ac1 = [record for record in records if record["label"] == "AC1"]
    assert len(ac1) == 1
    assert ac1[0]["criterion_hash"] == _criterion_hash(_statement(contract, "AC1"))
    assert ac1[0]["accepted_by"] != ac1[0]["proposed_by"]


def test_test_passes_checks_use_the_plain_pytest_shape() -> None:
    for entry in _load()["dod_evidence"]:
        for check in entry["checks"]:
            if check["check_type"] != "test_passes":
                continue
            parts = shlex.split(check["check_value"])
            assert parts[:3] == ["uv", "run", "pytest"], check["check_value"]
            assert "--frozen" not in parts
            assert parts[3].startswith("tests/")
            assert (REPO_ROOT / parts[3].split("::")[0]).is_file()


def test_ac1_failure_text_ends_with_the_receipts_own_reason() -> None:
    """Runs the J2 product path, so reverting the merged fix turns it red.

    The contract-only checks above read the contract and never reach the judge,
    so they pass with the fix reverted. This one drives a pool host that answers
    ``infra_error`` with its own reason through the J2 handler, and a host that
    answers with no reason through the same handler.
    """
    j2_receipt_detail.test_error_a_host_receipt_detail_reaches_the_failure_text()
    j2_receipt_detail.test_golden_a_completed_receipt_with_no_detail_keeps_todays_text()
