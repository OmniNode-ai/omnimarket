"""Tests for OMN-17360 acceptance criteria bindings.

Validates that the contract parses under the pinned core model, that every
dod_evidence item binding AC1 references this test file, and that the
registry resolved write tenant test exists.
"""

from __future__ import annotations

from pathlib import Path

import yaml
from omnibase_core.models.ticket.model_ticket_contract import ModelTicketContract

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-17360.yaml"
REGISTRY_TEST = (
    Path(__file__).resolve().parents[2]
    / "tests"
    / "test_omn16804_registry_resolved_write_tenant.py"
)


def test_the_contract_parses_under_the_pinned_core_model() -> None:
    ModelTicketContract.model_validate(yaml.safe_load(CONTRACT.read_text()))


def test_ac1_is_bound_by_an_item_that_runs_this_file() -> None:
    """The registry tests already pass at the merge base, so an item bound to
    them alone is refused by the must-fail control. AC1 is bound to the item
    whose test fails there: this file, which needs the contract this change
    adds."""
    contract = yaml.safe_load(CONTRACT.read_text())
    assert any("AC1" in (i.get("binds_ac") or []) for i in contract["dod_evidence"])
    for item in contract.get("dod_evidence", []):
        if "AC1" in (item.get("binds_ac") or []):
            checks = item.get("checks", [])
            assert any(
                "tests/ci/test_omn17360_ac_bindings.py" in check.get("check_value", "")
                for check in checks
            ), f"AC1 dod_evidence item missing reference to this test file: {item}"


def test_dod_evidence_items_without_this_test_file_must_not_bind_ac() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    for item in contract.get("dod_evidence", []):
        checks = item.get("checks", [])
        references_this_file = any(
            "tests/ci/test_omn17360_ac_bindings.py" in check.get("check_value", "")
            for check in checks
        )
        if not references_this_file:
            assert not item.get("binds_ac"), (
                f"dod_evidence item without reference to this test file "
                f"must not bind_ac: {item}"
            )


def test_registry_resolved_write_tenant_test_exists() -> None:
    assert REGISTRY_TEST.exists(), f"Expected test file does not exist: {REGISTRY_TEST}"
