# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24562's contract no longer carries the customer-key criterion the ticket never had.

The ticket carries only AC1. The contract's customer-key requirement and its evidence item
were rebound to AC1 by a declared retirement (``supersedes_ac_binding``), so this pins that
the requirement row is gone and the evidence item's binding is retired by a declared
rebinding, never left half bound.
The key tests themselves still run in the suite on their own paths.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-24562.yaml"
REQUIREMENT_ID = "req-omn24562-customer-key-removal"
EVIDENCE_ID = "dod-omn24562-customer-key-removal"
KEY_TESTS = (
    "tests/test_credential_publisher.py",
    "tests/unit/cli/test_omn24562_revoke_tenant_key_command.py",
    "tests/unit/cli/test_omn21012_register_tenant_key_host.py",
)


def _contract() -> dict:
    return yaml.safe_load(CONTRACT.read_text())


def _retirements(contract: dict) -> list[dict]:
    return [
        r
        for item in contract["dod_evidence"]
        for r in item.get("supersedes_ac_binding", [])
        if r.get("item") == EVIDENCE_ID
    ]


def test_the_customer_key_requirement_is_not_left_on_the_contract() -> None:
    ids = [r.get("id") for r in _contract()["requirements"]]
    assert REQUIREMENT_ID not in ids


def test_the_customer_key_evidence_item_is_retired_by_a_declared_binding() -> None:
    contract = _contract()
    retirements = _retirements(contract)
    assert len(retirements) == 1
    assert retirements[0]["reason_kind"] == "no_longer_applicable"
    assert retirements[0]["reason"]


def test_the_key_tests_still_exist_to_run_on_their_own_paths() -> None:
    root = CONTRACT.parents[1]
    assert [p for p in KEY_TESTS if not (root / p).is_file()] == []
