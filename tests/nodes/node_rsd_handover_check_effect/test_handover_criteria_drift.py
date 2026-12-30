# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Criteria drift, as the hand-off judges it, answered by the hand-over check (OMN-28204)."""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_rsd_handover_check_effect.models.model_rsd_handover_check import (
    EnumHandoverVerdict,
)

from .test_handover_check import (
    FAILS,
    PYTEST,
    _before_caller_inputs,
    _check,
    _contract,
    _repo,
    _Ticket,
)

pytestmark = pytest.mark.unit

AC1 = "AC1: the file holds the value"
AC2 = "AC2: the second behaviour"
AC3 = "AC3: the third behaviour"
ITEM = "contracts/OMN-1.yaml:criteria-drift:"


def _no_delivers() -> str:
    return _contract(delivers="[]")


@pytest.mark.parametrize("push", [True, False], ids=["pushed", "unpushed"])
def test_criteria_drift_before_push_names_every_added_label(
    tmp_path: Path, push: bool
) -> None:
    root = _repo(tmp_path, contract=_no_delivers(), push=push)
    result = _check(root, ticket=_Ticket(AC1, AC2, AC3))

    assert (
        result.line
        == f"RSD-HANDOVER NOT-READY item={ITEM}added=AC2,AC3 owed=not-selected"
    ), result
    assert "delivers: [AC1]" in result.tail


def test_criteria_drift_before_push_names_a_deleted_label(tmp_path: Path) -> None:
    result = _check(_repo(tmp_path, contract=_no_delivers()), ticket=_Ticket(AC2))

    assert result.item == f"{ITEM}added=AC2;deleted=AC1", result


def test_criteria_drift_before_push_leaves_what_delivers_leaves_out(
    tmp_path: Path,
) -> None:
    result = _check(_repo(tmp_path, contract=_contract()), ticket=_Ticket(AC1, AC2))

    assert result.line == "RSD-HANDOVER READY owed=0", result


def test_criteria_drift_before_push_is_not_a_label_the_base_already_binds(
    tmp_path: Path,
) -> None:
    """A claim of the base that the ticket has since dropped is not this change's."""
    base = _no_delivers()
    changed = base.replace(
        "context:\n",
        '      - id: "AC2"\n        statement: "AC2: the second behaviour"\ncontext:\n',
    ) + (
        '  - id: "dod-fixture-second"\n    description: "the second"\n'
        '    source: "manual"\n    binds_ac: ["AC2"]\n    checks:\n'
        '      - check_type: "test_passes"\n'
        f'        check_value: "{PYTEST} tests/test_selected.py -q"\n'
        '        cwd: "."\n'
    )
    root = _repo(
        tmp_path,
        base_files={"contracts/OMN-1.yaml": _before_caller_inputs(base)},
        change_files={"contracts/OMN-1.yaml": changed},
    )
    result = _check(root, ticket=_Ticket(AC2, AC3))

    assert result.item == f"{ITEM}added=AC3", result
    assert "delivers: [AC2]" in result.tail


def test_criteria_drift_before_push_skips_a_contract_the_change_leaves_alone(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path, base_files={"contracts/OMN-1.yaml": _no_delivers()}, push=False
    )
    ticket = _Ticket(AC2)
    result = _check(root, ticket=ticket)

    assert "push it first" in result.why, result
    assert ticket.reads == []


def test_criteria_drift_before_push_cannot_check_an_unreadable_ticket(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract())
    result = _check(root, ticket=_Ticket(reason="the bus is away"))

    assert result.verdict is EnumHandoverVerdict.CANNOT_CHECK, result
    assert "OMN-1" in result.why
    assert "the bus is away" in result.why


def test_criteria_drift_before_push_unreadable_ticket_hides_no_red(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), selected_test=FAILS)
    result = _check(root, ticket=_Ticket(reason="the bus is away"))

    assert result.verdict is EnumHandoverVerdict.NOT_READY, result
    assert result.item == "tests/test_selected.py::test_it"


def test_criteria_drift_before_push_unreadable_ticket_keeps_the_push_answer(
    tmp_path: Path,
) -> None:
    root = _repo(tmp_path, contract=_contract(), push=False)
    result = _check(root, ticket=_Ticket(reason="the bus is away"))

    assert "push it first" in result.why, result
