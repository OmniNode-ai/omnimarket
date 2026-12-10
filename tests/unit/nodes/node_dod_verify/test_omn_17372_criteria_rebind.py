# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-17372 -- criteria drift names the live ticket's AC ids, the contract edit and the rebind command.

The shape is omnibase_infra#2250: the contract declares AC5 AC6 AC7 and the live
ticket carries AC1 AC2 AC3 AC5. The refusal must say which ids the ticket carries,
the exact edit, and the command that rewrites the contract's ids from the ticket.
"""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import criteria_body

_DRIFT = "omnimarket.nodes.node_dod_verify.services.criteria_drift"
_CLI = "omnimarket.nodes.node_dod_verify.services.rebind_criteria_cli"


def _resolve(module: str, name: str) -> Any:
    """Resolve a symbol this change adds at call time.

    A module-level import would fail collection (exit 2) at the merge base, which
    the repo-evidence must-fail control reads as "could not run". Resolving inside
    the test makes each test fail by assertion there instead.
    """
    return getattr(importlib.import_module(module), name)


def evaluate_criteria(*a: Any) -> Any:
    return _resolve(_DRIFT, "evaluate_criteria")(*a)


def extract_criteria_pins(*a: Any) -> Any:
    return _resolve(_DRIFT, "extract_criteria_pins")(*a)


def rebind_command(*a: Any) -> Any:
    return _resolve(_DRIFT, "rebind_command")(*a)


def rebind_contract(*a: Any) -> Any:
    return _resolve(_DRIFT, "rebind_contract")(*a)


def rebind_criteria_main(*a: Any) -> Any:
    return _resolve(_CLI, "rebind_criteria_main")(*a)


pytestmark = pytest.mark.unit

_TICKET = "OMN-20999"
_CONTRACT_LABELS = ("AC5", "AC6", "AC7")
_LIVE = {f"AC{n}": f"AC{n}: live statement {n}" for n in (1, 2, 3, 5)}


def _contract() -> dict[str, Any]:
    return {
        "schema_version": "1.0.0",
        "ticket_id": _TICKET,
        "title": "#2250 shape",
        "requirements": [
            {
                "id": "req-acceptance",
                "statement": "transcribed",
                "acceptance": [
                    {"id": label, "statement": f"{label}: old statement"}
                    for label in _CONTRACT_LABELS
                ],
            }
        ],
        "dod_evidence": [],
    }


def _check() -> Any:
    contract = _contract()
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    read = ModelTicketCriteriaRead(ticket_id=_TICKET, description=criteria_body(_LIVE))
    return evaluate_criteria(pins, _TICKET, read, read)


def test_refusal_names_live_ids_edit_and_rebind_command() -> None:
    message = _check().message(_TICKET)
    assert "live ticket AC ids: AC1, AC2, AC3, AC5" in message
    assert "contract edit: drop AC6, AC7; add AC1, AC2, AC3" in message
    assert rebind_command(_TICKET) in message
    assert rebind_command(_TICKET).startswith(
        "uv run python -m omnimarket.nodes.node_dod_verify"
    )


def test_rebind_rewrites_contract_ids_from_the_live_ticket() -> None:
    rebound = rebind_contract(_contract(), criteria_body(_LIVE))
    acceptance = rebound["requirements"][0]["acceptance"]
    assert [a["id"] for a in acceptance] == ["AC1", "AC2", "AC3", "AC5"]
    assert acceptance[3]["statement"] == _LIVE["AC5"]
    # Idempotent: a rebound contract carries no drift against the same ticket.
    pins = extract_criteria_pins(rebound, rebound["dod_evidence"])
    assert pins is not None
    read = ModelTicketCriteriaRead(ticket_id=_TICKET, description=criteria_body(_LIVE))
    assert not evaluate_criteria(pins, _TICKET, read, read).refused
    assert rebind_contract(rebound, criteria_body(_LIVE)) == rebound


def test_rebind_command_writes_the_contract(tmp_path: Path) -> None:
    contract_path = tmp_path / f"{_TICKET}.yaml"
    contract_path.write_text(yaml.safe_dump(_contract(), sort_keys=False))
    body = tmp_path / "ticket.md"
    body.write_text(criteria_body(_LIVE))
    # Without --write nothing changes.
    assert (
        rebind_criteria_main(
            [
                "--ticket-id",
                _TICKET,
                "--contract-path",
                str(contract_path),
                "--description-file",
                str(body),
            ]
        )
        == 0
    )
    assert yaml.safe_load(contract_path.read_text()) == _contract()
    assert (
        rebind_criteria_main(
            [
                "--ticket-id",
                _TICKET,
                "--contract-path",
                str(contract_path),
                "--description-file",
                str(body),
                "--write",
            ]
        )
        == 0
    )
    written = yaml.safe_load(contract_path.read_text())
    assert [a["id"] for a in written["requirements"][0]["acceptance"]] == [
        "AC1",
        "AC2",
        "AC3",
        "AC5",
    ]


def test_ticket_with_no_criteria_refuses_rebind(tmp_path: Path) -> None:
    contract_path = tmp_path / f"{_TICKET}.yaml"
    contract_path.write_text(yaml.safe_dump(_contract(), sort_keys=False))
    body = tmp_path / "ticket.md"
    body.write_text("no criteria here\n")
    assert (
        rebind_criteria_main(
            [
                "--ticket-id",
                _TICKET,
                "--contract-path",
                str(contract_path),
                "--description-file",
                str(body),
                "--write",
            ]
        )
        == 1
    )
    assert yaml.safe_load(contract_path.read_text()) == _contract()
