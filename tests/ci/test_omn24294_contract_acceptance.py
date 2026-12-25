# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-24294: contracts/OMN-24294.yaml carries accepted bindings for AC1 and AC2.

An accepted binding is recorded under context.ac_binding_provenance with the
sha256 of the criterion statement (whitespace normalised), so a change to the
criterion's line leaves the record stale. These tests read the contract the way
the acceptance gate does.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-24294.yaml"
BINDINGS = {"AC1": "dod-omn24294-ac1", "AC2": "dod-omn24294-ac2"}


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-24294.yaml must be a mapping"
    return loaded


def _statement(contract: dict[str, Any], label: str) -> str:
    for requirement in contract["requirements"]:
        for acceptance in requirement["acceptance"]:
            if acceptance["id"] == label:
                return str(acceptance["statement"])
    raise AssertionError(f"{label} is not declared")


def _criterion_hash(statement: str) -> str:
    return hashlib.sha256(" ".join(statement.split()).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("label", sorted(BINDINGS))
def test_criterion_has_an_accepted_binding_pinned_to_its_statement(label: str) -> None:
    contract = _load()
    provenance = contract["context"]["ac_binding_provenance"]
    records = [r for r in provenance[BINDINGS[label]] if r["label"] == label]
    assert len(records) == 1
    assert records[0]["criterion_hash"] == _criterion_hash(_statement(contract, label))
    assert records[0]["accepted_by"] != records[0]["proposed_by"]
