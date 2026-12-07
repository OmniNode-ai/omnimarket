# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26963 -- node_dod_verify reads the ticket contract's ``delivers`` field.

``delivers`` (omnibase_core ``ModelTicketContract.delivers``, OMN-26961) lists the
acceptance-criterion labels one change delivers. Empty means every live criterion
of the ticket. The verifier held a change to every live criterion regardless, so a
slice of a multi-criterion ticket could be neither bound nor dropped.

* a known good ``delivers`` (a subset naming the bound criteria) passes both the
  criteria-drift check and the unbound-criteria rule;
* a known bad one (names a criterion no item binds, or leaves a delivered
  criterion unbound) is still refused;
* an absent or empty ``delivers`` keeps the old behaviour: every criterion.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    derive_falsifier_items,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
    merge_criteria_pins,
)
from omnimarket.occ_contract_pin import criterion_hash
from tests.test_dod_verify_acceptance_basis import _contract
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import criteria_body

pytestmark = pytest.mark.unit

_FALSIFIER = "uv run pytest tests/test_a.py -q -k a_case"
_LABELS = ("AC1", "AC2", "AC3")


def _statement(label: str) -> str:
    return f"{label}: does a thing -- falsifier: {_FALSIFIER}"


def _contract_with(
    delivers: Any, declared: tuple[str, ...] = _LABELS
) -> dict[str, Any]:
    """AC1 bound by this change; the contract's requirements declare ``declared``."""
    contract = _contract(falsifiers={"AC1": _FALSIFIER})
    contract["dod_evidence"][0]["ac_bindings"][0]["criterion_hash"] = criterion_hash(
        _statement("AC1")
    )
    contract["requirements"] = [
        {"id": "R1", "acceptance": [{"id": label} for label in declared]}
    ]
    if delivers is not None:
        contract["delivers"] = delivers
    return contract


def _drift_contract(delivers: Any) -> dict[str, Any]:
    """The live ticket carries AC1..AC3 but the contract only ever claimed AC1."""
    return _contract_with(delivers, declared=("AC1",))


def _drift(contract: dict[str, Any]) -> tuple[Any, ...]:
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    body = criteria_body({label: _statement(label) for label in _LABELS})
    drift, _ = compare_criteria(pins, "OMN-20999", body)
    return drift


def _unbound(contract: dict[str, Any]) -> tuple[str, ...]:
    _, summary = derive_falsifier_items(
        contract,
        contract["dod_evidence"],
        repo_candidates=(),
        path_exists=lambda _repo, _path: False,
        declared_runner=lambda _repo, _path: None,
    )
    return summary.unbound_criteria


def test_known_good_delivers_passes_drift_and_unbound() -> None:
    assert _drift(_drift_contract(["AC1"])) == ()
    assert _unbound(_contract_with(["AC1"])) == ()


def test_known_good_delivers_label_form_is_canonical() -> None:
    assert _drift(_drift_contract(["ac1"])) == ()
    assert _unbound(_contract_with(["ac1"])) == ()


def test_known_bad_delivers_naming_an_unbound_criterion_is_refused() -> None:
    [drift] = _drift(_drift_contract(["AC1", "AC2"]))
    assert (drift.kind, drift.label) == (EnumCriteriaDriftKind.ADDED, "AC2")
    assert _unbound(_contract_with(["AC1", "AC2"])) == ("AC2",)


@pytest.mark.parametrize("delivers", [None, [], "AC1", [3], [""]])
def test_absent_or_malformed_delivers_holds_the_change_to_every_criterion(
    delivers: Any,
) -> None:
    assert sorted(d.label for d in _drift(_drift_contract(delivers))) == ["AC2", "AC3"]
    assert _unbound(_contract_with(delivers)) == ("AC2", "AC3")


def test_a_peer_contract_delivering_everything_widens_the_merged_pins() -> None:
    narrow_contract = _contract_with(["AC1"])
    narrow = extract_criteria_pins(narrow_contract, narrow_contract["dod_evidence"])
    wide_contract = _contract_with(None)
    wide = extract_criteria_pins(wide_contract, wide_contract["dod_evidence"])
    assert narrow is not None
    assert wide is not None
    merged = merge_criteria_pins([("a", narrow), ("b", wide)])
    assert merged is not None
    assert merged.delivers == ()
