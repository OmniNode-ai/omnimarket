# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-22546: contracts/OMN-22546.yaml carries an accepted binding for AC1.

The contract binds AC1 to a test_passes check. An accepted binding is recorded
under context.ac_binding_provenance with the sha256 of the criterion statement
(whitespace normalised), so a change to the criterion's line leaves the record
stale. These tests read the contract the way the acceptance gate does.
"""

from __future__ import annotations

import hashlib
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-22546.yaml"


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-22546.yaml must be a mapping"
    return loaded


def _statement(contract: dict[str, Any], label: str) -> str:
    for requirement in contract["requirements"]:
        for acceptance in requirement["acceptance"]:
            if acceptance["id"] == label:
                return str(acceptance["statement"])
    raise AssertionError(f"{label} is not declared")


def _criterion_hash(statement: str) -> str:
    return hashlib.sha256(" ".join(statement.split()).encode("utf-8")).hexdigest()


def test_ac1_has_an_accepted_binding_pinned_to_its_statement() -> None:
    contract = _load()
    records = contract["context"]["ac_binding_provenance"][
        "dod-omn22546-ac1-accepted-20261124t1945z"
    ]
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
            assert "-k" not in parts
            assert parts[3].startswith("tests/")
            assert (REPO_ROOT / parts[3].split("::")[0]).is_file()
