# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26934 -- a slice of a multi-repository ticket binds the other criteria as delivered_by.

The criteria-drift check refuses a change unless every live criterion of its ticket
is bound in its contract, so one repository's slice could never pass honestly. A
``dod_evidence`` item may now carry ``delivered_by: [{label, change}]``.

* AC1 -- the drift check and the unbound-criteria rule accept a criterion bound as
  delivered_by; a slice binding all its other criteria that way is not refused.
* AC2 -- the Done write refuses while any delivered_by change is not merged,
  unreadable, or has no reader to ask; it passes once every one is merged.
* AC3 -- a criterion with no binding of any kind, or a malformed delivered_by
  entry, is still refused.
"""

from __future__ import annotations

from copy import deepcopy
from typing import Any

import pytest

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    EnumRepoEvidenceOutcome,
)
from omnimarket.nodes.node_dod_verify.services.ac_delivered_by import (
    delivered_by_entries,
    parse_change,
)
from omnimarket.nodes.node_dod_verify.services.ac_falsifier_checks import (
    derive_falsifier_items,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)
from omnimarket.nodes.node_dod_verify.services.durable_evidence_gate import (
    evaluate_repo_evidence,
)
from omnimarket.occ_contract_pin import criterion_hash
from tests.test_dod_verify_acceptance_basis import _contract
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import criteria_body
from tests.unit.nodes.node_dod_verify.test_durable_gate_repo_first_omn_20071 import (
    _DESCRIPTION,
    _HEAD,
    _MERGE,
    _REPO,
    _TICKET,
    _green_readers,
    _pr,
)
from tests.unit.nodes.node_dod_verify.test_durable_gate_repo_first_omn_20071 import (
    _contract as _repo_contract,
)

pytestmark = pytest.mark.unit

_FALSIFIERS = {
    "AC1": "uv run pytest tests/test_a.py -q -k a_case",
    "AC2": "uv run pytest tests/test_b.py -q",
    "AC3": "uv run pytest tests/test_c.py -q",
}
_CHANGE_2 = "OmniNode-ai/omnibase_infra#4001"
_CHANGE_3 = "OmniNode-ai/onex_change_control#900"


def _statement(label: str) -> str:
    return f"{label}: does a thing -- falsifier: {_FALSIFIERS[label]}"


def _delivered(label: str, change: str) -> dict[str, str]:
    return {"label": label, "change": change}


def _slice_contract(*delivered: dict[str, str]) -> dict[str, Any]:
    """AC1 bound by this change; the labels in ``delivered`` bound as delivered_by."""
    contract = _contract(falsifiers={"AC1": _FALSIFIERS["AC1"]})
    contract["dod_evidence"][0]["ac_bindings"][0]["criterion_hash"] = criterion_hash(
        _statement("AC1")
    )
    contract["requirements"] = [
        {
            "id": "R1",
            "acceptance": [
                {"id": label}
                for label in (
                    "AC1",
                    *(
                        d["label"]
                        for d in delivered
                        if d.get("label") and parse_change(d.get("change"))
                    ),
                )
            ],
        }
    ]
    contract["dod_evidence"].append(
        {
            "id": "dod-delivered-elsewhere",
            "description": "Criteria other changes deliver.",
            "checks": [{"check_type": "command", "check_value": "true"}],
            "delivered_by": list(delivered),
        }
    )
    return contract


def _items(contract: dict[str, Any]) -> list[Any]:
    items: list[Any] = contract["dod_evidence"]
    return items


def _drift(contract: dict[str, Any], labels: tuple[str, ...]) -> tuple[Any, ...]:
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    body = criteria_body({label: _statement(label) for label in labels})
    drift, _ = compare_criteria(pins, "OMN-20999", body)
    return drift


def _unbound(contract: dict[str, Any]) -> tuple[str, ...]:
    _, summary = derive_falsifier_items(
        contract,
        _items(contract),
        repo_candidates=(),
        path_exists=lambda _repo, _path: False,
        declared_runner=lambda _repo, _path: None,
    )
    return summary.unbound_criteria


# ---- AC1 ------------------------------------------------------------------ #


def test_ac1_drift_check_accepts_criteria_bound_as_delivered_by() -> None:
    contract = _slice_contract(
        _delivered("AC2", _CHANGE_2), _delivered("AC3", _CHANGE_3)
    )
    assert _drift(contract, ("AC1", "AC2", "AC3")) == ()


def test_ac1_unbound_criteria_rule_counts_delivered_by_as_bound() -> None:
    contract = _slice_contract(
        _delivered("AC2", _CHANGE_2), _delivered("AC3", _CHANGE_3)
    )
    assert _unbound(contract) == ()


def test_ac1_delivered_by_label_form_matches_the_ticket_label() -> None:
    contract = _slice_contract(_delivered("ac2", _CHANGE_2))
    assert _drift(contract, ("AC1", "AC2")) == ()


def test_change_reference_grammar() -> None:
    assert parse_change("omnimarket#7371") == "omnimarket#7371"
    assert (
        parse_change(" OmniNode-ai/omnimarket#7371 ") == "OmniNode-ai/omnimarket#7371"
    )
    for bad in ("omnimarket", "omnimarket#0", "#12", "a/b/c#1", 7, None, ""):
        assert parse_change(bad) is None


# ---- AC3 ------------------------------------------------------------------ #


def test_ac3_a_live_criterion_with_no_binding_is_still_refused_as_drift() -> None:
    contract = _slice_contract(_delivered("AC2", _CHANGE_2))
    [drift] = _drift(contract, ("AC1", "AC2", "AC3"))
    assert drift.kind is EnumCriteriaDriftKind.ADDED
    assert drift.label == "AC3"


def test_ac3_the_unbound_criteria_rule_still_names_a_criterion_with_no_binding() -> (
    None
):
    contract = _slice_contract(_delivered("AC2", _CHANGE_2))
    contract["requirements"][0]["acceptance"].append({"id": "AC3"})
    assert _unbound(contract) == ("AC3",)


@pytest.mark.parametrize(
    "entry",
    [
        {"label": "AC3", "change": "not-a-change"},
        {"label": "AC3", "change": "omnimarket#0"},
        {"label": "", "change": _CHANGE_3},
        {"change": _CHANGE_3},
        {"label": "AC3"},
    ],
)
def test_ac3_a_malformed_delivered_by_entry_binds_nothing(
    entry: dict[str, str],
) -> None:
    contract = _slice_contract(_delivered("AC2", _CHANGE_2), entry)
    assert delivered_by_entries(_items(contract))[-1].label == "AC2"
    [drift] = _drift(contract, ("AC1", "AC2", "AC3"))
    assert (drift.kind, drift.label) == (EnumCriteriaDriftKind.ADDED, "AC3")


def test_ac3_done_write_refuses_an_unbound_criterion_even_with_delivered_by() -> None:
    contract: dict[str, Any] = _repo_contract(["AC1"])
    contract["dod_evidence"][0]["delivered_by"] = [_delivered("AC9", _CHANGE_2)]
    verdict = _evaluate(contract, lambda _change: True)
    assert verdict.outcome is EnumRepoEvidenceOutcome.REFUSED
    assert "AC2" in verdict.detail


# ---- AC2 ------------------------------------------------------------------ #


def _evaluate(contract: dict[str, object], merged: Any) -> Any:
    readers = _green_readers(contract)
    return evaluate_repo_evidence(
        _TICKET,
        _DESCRIPTION,
        (_pr(),),
        read_repo_contract=readers["read_repo_contract"],
        read_repo_check_runs=readers["read_repo_check_runs"],
        read_change_merged=merged,
    )


def _delivering_contract() -> dict[str, Any]:
    contract: dict[str, Any] = deepcopy(_repo_contract(["AC1"]))
    contract["dod_evidence"][0]["delivered_by"] = [_delivered("AC2", _CHANGE_2)]
    return contract


def test_ac2_done_write_refuses_while_a_delivered_by_change_is_open() -> None:
    asked: list[str] = []

    def merged(change: str) -> bool:
        asked.append(change)
        return False

    verdict = _evaluate(_delivering_contract(), merged)
    assert verdict.outcome is EnumRepoEvidenceOutcome.REFUSED
    assert _CHANGE_2 in verdict.detail
    assert "not merged" in verdict.detail
    assert asked == [_CHANGE_2]


def test_ac2_done_write_passes_once_the_delivered_by_change_is_merged() -> None:
    verdict = _evaluate(_delivering_contract(), lambda change: change == _CHANGE_2)
    assert verdict.outcome is EnumRepoEvidenceOutcome.PASSED, verdict.detail
    assert f"AC2<-dod-1 delivered_by {_CHANGE_2}" in verdict.detail


def test_ac2_done_write_refuses_an_unreadable_merge_state() -> None:
    verdict = _evaluate(_delivering_contract(), lambda _change: None)
    assert verdict.outcome is EnumRepoEvidenceOutcome.REFUSED
    assert "unreadable" in verdict.detail


def test_ac2_done_write_refuses_with_no_merge_reader() -> None:
    verdict = _evaluate(_delivering_contract(), None)
    assert verdict.outcome is EnumRepoEvidenceOutcome.REFUSED
    assert "no merge reader" in verdict.detail


def test_ac2_one_open_change_among_merged_ones_refuses() -> None:
    contract = _delivering_contract()
    contract["dod_evidence"][0]["delivered_by"].append(_delivered("AC1", _CHANGE_3))
    verdict = _evaluate(contract, lambda change: change == _CHANGE_2)
    assert verdict.outcome is EnumRepoEvidenceOutcome.REFUSED
    assert _CHANGE_3 in verdict.detail
    assert _CHANGE_2 not in verdict.detail


def test_ac2_a_contract_without_delivered_by_needs_no_reader() -> None:
    verdict = _evaluate(_repo_contract(["AC1"], ["AC2"]), None)
    assert verdict.outcome is EnumRepoEvidenceOutcome.PASSED, verdict.detail


_ = (_HEAD, _MERGE, _REPO)
