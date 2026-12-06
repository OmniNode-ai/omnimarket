# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-24138: contracts/OMN-24138.yaml carries accepted bindings for AC2.

The contract binds AC2 to two test_passes items. An accepted binding is recorded
under context.ac_binding_provenance with the sha256 of the criterion statement
(whitespace normalised), so a change to the criterion's line leaves the record
stale. These tests read the contract the way the acceptance gate does.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_PATH = REPO_ROOT / "contracts" / "OMN-24138.yaml"
ACCEPTED_AC2_ITEMS = (
    "dod-omn24138-ac2",
    "dod-omn24138-ticket-read-failure-unread",
)


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict), "contracts/OMN-24138.yaml must be a mapping"
    return loaded


def _statement(contract: dict[str, Any], label: str) -> str:
    for requirement in contract["requirements"]:
        for acceptance in requirement["acceptance"]:
            if acceptance["id"] == label:
                return str(acceptance["statement"])
    raise AssertionError(f"{label} is not declared")


def _criterion_hash(statement: str) -> str:
    return hashlib.sha256(" ".join(statement.split()).encode("utf-8")).hexdigest()


@pytest.mark.parametrize("item_id", ACCEPTED_AC2_ITEMS)
def test_ac2_has_an_accepted_binding_pinned_to_its_statement(item_id: str) -> None:
    contract = _load()
    records = contract["context"]["ac_binding_provenance"][item_id]
    ac2 = [record for record in records if record["label"] == "AC2"]
    assert len(ac2) == 1
    assert ac2[0]["criterion_hash"] == _criterion_hash(_statement(contract, "AC2"))
    assert ac2[0]["accepted_by"] != ac2[0]["proposed_by"]


@pytest.mark.parametrize("item_id", ACCEPTED_AC2_ITEMS)
def test_accepted_items_bind_ac2(item_id: str) -> None:
    items = {entry["id"]: entry for entry in _load()["dod_evidence"]}
    assert "AC2" in items[item_id]["binds_ac"]


def test_accepted_item_runs_a_test_the_merged_fix_makes_pass() -> None:
    """The repo-evidence control reverts the merged fix and expects the bound
    tests to fail. A check that reads only the contract passes with the fix
    reverted ("always-pass"), and the revert of the fix does not apply at dev
    any more, so the control runs at its parent: the accepted item also runs
    a test of the ticket read failure behaviour the fix added, which fails there."""
    items = {entry["id"]: entry for entry in _load()["dod_evidence"]}
    command = items["dod-omn24138-ac2-accepted-20261203t0145z"]["checks"][0][
        "check_value"
    ]
    assert "test_ticket_read_failure_acceptance.py" in command
