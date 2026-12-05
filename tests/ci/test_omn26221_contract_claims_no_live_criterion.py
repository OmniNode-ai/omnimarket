"""The OMN-26221 contract claims no criterion label: its workspace tests are a first step, not AC1 to AC4."""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    extract_criteria_pins,
)

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26221.yaml"


def test_contract_records_no_criterion_so_none_can_drift() -> None:
    contract = yaml.safe_load(CONTRACT.read_text())
    assert extract_criteria_pins(contract, contract["dod_evidence"]) is None
