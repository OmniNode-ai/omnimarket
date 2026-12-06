"""The OMN-26221 contract binds its own evidence to a live criterion label, and only a live one.

The merge-base control of repo-evidence / dod-verify refuses a contract whose
dod_evidence binds no criterion ("zero bound checks"), and the criteria-drift
check refuses a contract that declares criteria whose text is not the ticket's.
So the contract must bind at least one item to a live label (AC1 to AC4) and
must not declare acceptance text of its own.
"""

from __future__ import annotations

from pathlib import Path

import yaml

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26221.yaml"
LIVE_LABELS = frozenset({"AC1", "AC2", "AC3", "AC4"})


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def test_an_evidence_item_binds_a_live_criterion_label() -> None:
    items = _contract()["dod_evidence"]
    assert isinstance(items, list)
    bound = {label for item in items for label in item.get("binds_ac", [])}
    assert bound, (
        "no dod_evidence item binds a criterion; the merge-base control refuses zero bound checks"
    )
    assert bound <= LIVE_LABELS, (
        f"bound labels not on the live ticket: {sorted(bound - LIVE_LABELS)}"
    )


def test_the_contract_declares_no_acceptance_text_of_its_own() -> None:
    requirements = _contract()["requirements"]
    assert isinstance(requirements, list)
    for requirement in requirements:
        assert requirement.get("acceptance") == []
