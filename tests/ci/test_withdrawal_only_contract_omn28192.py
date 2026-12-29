# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A change that only withdraws claims the live ticket does not carry has an accepted form (OMN-28192)."""

from __future__ import annotations

from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_evidence_binds_check_compute.handlers.handler_dod_evidence_binds_check import (
    HandlerDodEvidenceBindsCheck,
)
from omnimarket.nodes.node_dod_evidence_binds_check_compute.models.model_binds_check import (
    ModelBindsCheckRequest,
)
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services import criteria_ticket_read
from omnimarket.nodes.node_dod_verify.services.contract_prerequisite import (
    contract_prerequisite,
)
from omnimarket.nodes.node_github_repo_write_effect.models import (
    ModelRepoWriteCompleted,
)
from tests.ci.test_pr_create_own_evidence_bound_omn28192 import _Github, _open

pytestmark = pytest.mark.unit

TICKET = "OMN-26400"  # the ticket the shared open-step fake serves
# The live ticket carries AC1 only; AC2 was withdrawn from it.
BODY = "## Acceptance criteria\n\n- [ ] AC1: it holds\n"


class _Ticket:
    def __init__(self, description: str | None = BODY) -> None:
        self.description = description

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        if self.description is None:
            return ModelTicketCriteriaRead(
                ticket_id=ticket_id, unavailable_reason="no lane"
            )
        return ModelTicketCriteriaRead(
            ticket_id=ticket_id, description=self.description
        )


def _item(item_id: str, **extra: Any) -> dict[str, Any]:
    check = {
        "check_type": "test_passes",
        "check_value": f"uv run pytest tests/{item_id}.py -q",
        "cwd": ".",
    }
    return {"id": item_id, "source": "manual", "checks": [check], **extra}


def _entry(label: str = "AC2", item: str = "dod-old", **extra: Any) -> dict[str, Any]:
    return {
        "item": item,
        "label": label,
        "reason_kind": "no_longer_applicable",
        "reason": "the ticket no longer carries this criterion",
        "retired_by": "lane",
        "retired_at": "2026-12-28T00:00:00Z",
        **extra,
    }


KEPT = _item("dod-kept", binds_ac=["AC1"])
OLD = _item("dod-old", binds_ac=["AC2"])
CARRIER = _item("dod-withdraw", supersedes_ac_binding=[_entry()])


def _contract(*items: dict[str, Any]) -> str:
    acceptance = [{"id": "AC1", "statement": "AC1: it holds"}]
    return yaml.safe_dump(
        {
            "schema_version": "1.0.0",
            "ticket_id": TICKET,
            "requirements": [{"id": "r", "acceptance": acceptance}],
            "dod_evidence": list(items),
        }
    )


BASE = _contract(KEPT, OLD)


def _judged(head: str, ticket: _Ticket) -> tuple[str | None, tuple[str, ...]]:
    """What the pre-push/open step and the commit check each answer."""
    refusal = contract_prerequisite(TICKET, head, base_text=BASE, ticket_reader=ticket)
    result = HandlerDodEvidenceBindsCheck().handle(
        ModelBindsCheckRequest(
            head_text=head,
            base_text=BASE,
            ticket_text=ticket.read(TICKET).description,
        )
    )
    return refusal, result.violations


@pytest.mark.parametrize(
    "head",
    [
        _contract(KEPT, OLD, CARRIER),
        _contract({**KEPT, "supersedes_ac_binding": [_entry()]}, OLD),
    ],
    ids=["new-carrier", "existing-item-gains-entry"],
)
def test_withdrawal_only_contract_is_accepted(head: str) -> None:
    assert _judged(head, _Ticket()) == (None, ())


@pytest.mark.parametrize(
    ("head", "ticket"),
    [
        (_contract(KEPT, OLD, CARRIER), _Ticket(BODY + "- [ ] AC2: still here\n")),
        (_contract(KEPT, OLD, CARRIER), _Ticket(None)),
        (_contract(KEPT, OLD, CARRIER, _item("dod-extra")), _Ticket()),
        (
            _contract(KEPT, OLD, CARRIER, _item("dod-extra", binds_ac=["AC9"])),
            _Ticket(),
        ),
        (_contract(KEPT, {**OLD, "description": "changed"}, CARRIER), _Ticket()),
        (_contract(OLD, CARRIER), _Ticket()),
        (
            _contract(
                KEPT,
                OLD,
                _item("dod-withdraw", supersedes_ac_binding=[_entry(reason="no")]),
            ),
            _Ticket(),
        ),
    ],
    ids=[
        "ticket-carries-label",
        "ticket-unread",
        "adds-unbound-item",
        "adds-binding",
        "alters-item",
        "removes-item",
        "retirement-rules-refuse",
    ],
)
def test_withdrawal_only_contract_refusals_stand(head: str, ticket: _Ticket) -> None:
    refusal, violations = _judged(head, ticket)

    # The open step answers what it answers with no ticket read at all, and the commit check refuses.
    assert refusal == _judged(head, _Ticket(None))[0]
    assert violations


def test_withdrawal_only_contract_refusal_names_the_partial_change_remedy() -> None:
    refusal, _ = _judged(_contract(KEPT, OLD, _item("dod-part")), _Ticket())

    assert refusal is not None
    assert "zero bound checks" in refusal
    assert "proves only part" in refusal
    assert f"onex ticket append-criteria {TICKET}" in refusal


async def test_withdrawal_only_contract_opens_a_pull_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        criteria_ticket_read, "contract_ticket_reader", lambda _path: _Ticket()
    )
    github = _Github(
        "OmniNode-ai/omnibase_core",
        yaml.safe_load(_contract(KEPT, OLD, CARRIER)),
        base=yaml.safe_load(BASE),
    )

    result = await _open(github)

    assert isinstance(result, ModelRepoWriteCompleted)
    assert github.created == 1
