"""The second half of the dod_evidence acceptance contracts, dealt alternately."""

import pytest

from tests.nodes.work_contract_support import (
    DOD_CONTRACTS,
    check_controls_and_evaluator_immutability,
    check_negative_control_and_determinism,
)


@pytest.mark.parametrize("contract", DOD_CONTRACTS[1::2], ids=lambda c: c.contract_id)
def test_negative_control_and_determinism(contract):
    check_negative_control_and_determinism(contract)


@pytest.mark.parametrize("contract", DOD_CONTRACTS[1::2], ids=lambda c: c.contract_id)
def test_controls_and_evaluator_immutability(contract):
    check_controls_and_evaluator_immutability(contract)
