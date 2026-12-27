# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28633 -- the local Done gate compares a criterion's words, not only its label.

The hosted pre-merge check already refuses a statement that does not hold the ticket's
text under the same label; these cases hold the verifier's local Done gate to the same.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_state import (
    EnumDodVerifyStatus,
    EnumEvidenceCheckStatus,
    ModelDodVerifyState,
)
from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
    EvidenceCollector,
)
from omnimarket.occ_contract_pin import criterion_hash
from tests.unit.nodes.node_dod_verify.omn_20858_ticket_reader import (
    RecordedTicketReader,
    criteria_body,
)

pytestmark = pytest.mark.unit

_TICKET = "OMN-90633"
_TICKET_TEXT = {
    label: f"{label}: the {label} answer is kept -- falsifier: uv run pytest a.py"
    for label in ("AC1", "AC2")
}
_OTHER_AC1 = "AC1: something else is true -- falsifier: uv run pytest a.py"


def _contract(tmp_path: Path, statements: dict[str, str]) -> Path:
    contract = {
        "schema_version": "1.0.0",
        "ticket_id": _TICKET,
        "requirements": [
            {
                "id": "req",
                "statement": "recorded",
                "acceptance": [
                    {"id": label, "statement": text}
                    for label, text in statements.items()
                ],
            }
        ],
        "dod_evidence": [
            {
                "id": f"dod-{label.lower()}",
                "description": "the bound behaviour",
                "source": "manual",
                "checks": [{"check_type": "command", "check_value": "true"}],
                "binds_ac": [label],
                "ac_bindings": [
                    {
                        "label": label,
                        "criterion_hash": criterion_hash(_TICKET_TEXT[label]),
                        "proposed_by": "lane-author",
                        "accepted_by": "lane-reviewer",
                    }
                ],
            }
            for label in statements
        ],
    }
    path = tmp_path / f"{_TICKET}.yaml"
    path.write_text(yaml.safe_dump(contract, sort_keys=False), encoding="utf-8")
    return path


def _verify(
    monkeypatch: pytest.MonkeyPatch,
    path: Path,
    audience: EnumDodVerifyExecutionAudience,
) -> ModelDodVerifyState:
    collector = EvidenceCollector(
        ticket_reader=RecordedTicketReader([criteria_body(_TICKET_TEXT)])
    )
    monkeypatch.setattr(
        HandlerDodVerify, "_make_collector", staticmethod(lambda: collector)
    )
    state = HandlerDodVerify().handle(
        ModelDodVerifyStartCommand(
            ticket_id=_TICKET,
            contract_path=str(path),
            execution_audience=audience,
        )
    )
    assert isinstance(state, ModelDodVerifyState)
    return state


def test_a_differing_statement_under_the_same_label_is_not_proven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _contract(tmp_path, {"AC1": _OTHER_AC1, "AC2": _TICKET_TEXT["AC2"]})

    state = _verify(monkeypatch, path, EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE)

    assert [(d.label, d.kind) for d in state.criteria_drift] == [
        ("AC1", EnumCriteriaDriftKind.RESTATED)
    ]
    assert state.status is not EnumDodVerifyStatus.VERIFIED
    by_label = {tuple(c.binds_ac): c.status for c in state.checks if c.binds_ac}
    assert by_label[("AC1",)] is EnumEvidenceCheckStatus.SKIPPED
    assert by_label[("AC2",)] is EnumEvidenceCheckStatus.VERIFIED


def test_statements_that_hold_the_ticket_words_stay_proven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _contract(tmp_path, dict(_TICKET_TEXT))

    state = _verify(monkeypatch, path, EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE)

    assert state.criteria_drift == ()
    assert state.status is EnumDodVerifyStatus.VERIFIED
