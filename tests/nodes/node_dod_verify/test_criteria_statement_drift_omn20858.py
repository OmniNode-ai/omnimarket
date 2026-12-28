# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-20858 AC5 -- a change cannot restate a ticket criterion in its own contract.

The recorded pair is pull request 2795 of the deployment repository at head a3e3fef2: its AC1
statement says the opposite of the ticket's AC1, and the comparison read only binding hashes,
so it reported no drift. The statements and the ticket text below are recorded, not live.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
import yaml

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.github_landing.model_github_http_exchange import (
    ModelGithubHttpRequest,
    ModelGithubHttpResponse,
)
from omnimarket.nodes.node_dod_criteria_check_effect.handlers.handler_dod_criteria_check import (
    HandlerDodCriteriaCheck,
)
from omnimarket.nodes.node_dod_criteria_check_effect.models import (
    ModelDodCriteriaCheckRequest,
)
from omnimarket.nodes.node_dod_verify.models.model_ticket_criteria_read import (
    ModelTicketCriteriaRead,
)
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
    merge_criteria_pins,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.bounded_commands import (
    NotReadyError,
)
from omnimarket.nodes.node_rsd_handover_check_effect.services.criteria_at_head import (
    check_criteria_at_head,
)

pytestmark = pytest.mark.unit

_TICKET = "OMN-27955"
_REL = f"contracts/{_TICKET}.yaml"

_TICKET_AC1 = (
    "AC1: the credential-resolve steps of m3-customer-pass-chain and "
    "c29-customer-byo-key name the cloud dev store reference and no lab store host "
    "-- falsifier: a red-first pytest over the workflow files that fails on today's "
    "main and passes on the branch"
)
_HEAD_AC1 = (
    "AC1: the credential-resolve steps of m3-customer-pass-chain and "
    "c29-customer-byo-key read the one name OPENROUTER_API_KEY from the lab settings "
    "store by reference with the runner's development store login, into memory only; "
    "no repository secret, cloud slot or file holds the key, and a runner that gets no "
    "key is refused with the reason -- falsifier: a red-first pytest that runs each "
    "step's own text against a loopback store and fails on the merge base"
)


def _body(*criteria: str) -> str:
    return "## Acceptance criteria\n\n" + "".join(f"- [ ] {c}\n" for c in criteria)


def _contract(**statements: str) -> dict[str, Any]:
    return {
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
        "dod_evidence": [{"id": "dod", "binds_ac": list(statements)}],
    }


def _pins(contract: dict[str, Any]) -> Any:
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    return pins


class _Reader:
    def __init__(self, description: str) -> None:
        self.description = description

    def read(self, ticket_id: str) -> ModelTicketCriteriaRead:
        return ModelTicketCriteriaRead(
            ticket_id=ticket_id, description=self.description
        )


def _hand_over(head: dict[str, Any], base: dict[str, Any] | None, body: str) -> None:
    check_criteria_at_head(
        _TICKET,
        yaml.safe_dump(head),
        None if base is None else yaml.safe_dump(base),
        _REL,
        _Reader(body),
    )


def test_the_recorded_2795_edit_is_refused_naming_the_label() -> None:
    with pytest.raises(NotReadyError, match=r"criteria-drift:changed=AC1"):
        _hand_over(
            _contract(AC1=_HEAD_AC1), _contract(AC1=_TICKET_AC1), _body(_TICKET_AC1)
        )


def test_a_new_contract_restating_a_ticket_label_is_refused() -> None:
    with pytest.raises(NotReadyError, match="AC1"):
        _hand_over(_contract(AC1=_HEAD_AC1), None, _body(_TICKET_AC1))


def test_the_comparator_names_the_label_and_the_restatement() -> None:
    drift, amendment = compare_criteria(
        _pins(_contract(AC1=_HEAD_AC1)),
        _TICKET,
        _body(_TICKET_AC1),
        base_statements=_pins(_contract(AC1=_TICKET_AC1)).statements,
    )
    assert [(d.kind, d.label) for d in drift] == [
        (EnumCriteriaDriftKind.RESTATED, "AC1")
    ]
    assert amendment is not None
    assert [e.label for e in amendment.restate] == ["AC1"]


@pytest.mark.parametrize(
    "statement",
    [
        _TICKET_AC1,
        # Without the label, without the falsifier, re-wrapped and re-marked.
        "the credential-resolve steps of `m3-customer-pass-chain` and\n"
        "c29-customer-byo-key name the cloud dev store reference and no lab store host.",
        "**AC1** -- The credential-resolve steps of m3-customer-pass-chain and "
        "c29-customer-byo-key name the cloud dev store reference and no lab store host "
        "(falsifier: pytest), in the two workflows",
    ],
)
def test_a_statement_that_holds_the_ticket_text_passes(statement: str) -> None:
    _hand_over(_contract(AC1=statement), None, _body(_TICKET_AC1))


def test_a_label_the_ticket_lacks_and_an_unchanged_statement_stay() -> None:
    head = _contract(AC1=_HEAD_AC1, AC9="AC9: this change's own extra criterion")
    drift, _ = compare_criteria(
        _pins(head),
        _TICKET,
        _body(_TICKET_AC1),
        # AC1 was already worded so on the base, only re-wrapped since.
        base_statements=_pins(
            _contract(AC1=_HEAD_AC1.replace(" read ", "\nread "))
        ).statements,
    )
    # AC9 is a label the ticket does not have: the existing DELETED rule alone judges it.
    assert [(d.kind, d.label) for d in drift] == [
        (EnumCriteriaDriftKind.DELETED, "AC9")
    ]


def test_a_caller_with_no_base_contract_judges_as_before() -> None:
    drift, amendment = compare_criteria(
        _pins(_contract(AC1=_HEAD_AC1)), _TICKET, _body(_TICKET_AC1)
    )
    assert (drift, amendment) == ((), None)


def test_a_delivers_list_does_not_set_a_restatement_aside() -> None:
    head = _contract(AC1=_HEAD_AC1, AC2="AC2: the second criterion")
    head["delivers"] = ["AC2"]
    with pytest.raises(NotReadyError, match=r"changed=AC1"):
        _hand_over(head, None, _body(_TICKET_AC1, "AC2: the second criterion"))


class _Github:
    """A recorded pull request: its head contract, its merge base and the base contract."""

    def __init__(self, head: dict[str, Any], base: dict[str, Any] | None) -> None:
        self.contracts = {"c" * 40: head, "b" * 40: base}

    async def send(self, request: ModelGithubHttpRequest) -> ModelGithubHttpResponse:
        body: dict[str, Any]
        if "/pulls/" in request.path:
            body = {
                "title": f"fix({_TICKET}): a change",
                "state": "open",
                "merged": False,
                "head": {"sha": "c" * 40},
                "base": {"sha": "d" * 40},
            }
        elif "/compare/" in request.path:
            body = {"merge_base_commit": {"sha": "b" * 40}}
        else:
            contract = self.contracts[request.path.rsplit("?ref=", 1)[1]]
            if contract is None:
                return ModelGithubHttpResponse(status=404, headers={})
            text = yaml.safe_dump(contract).encode()
            body = {"encoding": "base64", "content": base64.b64encode(text).decode()}
        return ModelGithubHttpResponse(status=200, headers={}, body=body)


class _Tracker:
    async def get_issue(self, issue_id: str) -> SimpleNamespace:
        return SimpleNamespace(identifier=issue_id, description=_body(_TICKET_AC1))

    async def close(self) -> None:
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base", "blocked"),
    [
        (_contract(AC1=_TICKET_AC1), True),
        (None, True),
        (_contract(AC1=_HEAD_AC1), False),
    ],
)
async def test_the_pre_merge_check_judges_against_the_merge_base(
    base: dict[str, Any] | None, blocked: bool
) -> None:
    async def factory() -> _Tracker:
        return _Tracker()

    handler = HandlerDodCriteriaCheck(
        transport=_Github(_contract(AC1=_HEAD_AC1), base), tracker_factory=factory
    )
    result = await handler.handle(
        ModelDodCriteriaCheckRequest(
            correlation_id=uuid4(),
            repo="OmniNode-ai/omnibase_infra",
            pr_number=2795,
            head_sha="c" * 40,
        )
    )
    assert result.merge_blocked is blocked, result.reason
    assert ("AC1 statement restated" in result.reason) is blocked


def test_statements_of_several_contracts_are_all_judged() -> None:
    merged = merge_criteria_pins(
        [
            ("a", _pins(_contract(AC1=_TICKET_AC1))),
            ("b", _pins(_contract(AC1=_HEAD_AC1))),
        ]
    )
    assert merged is not None
    drift, _ = compare_criteria(merged, _TICKET, _body(_TICKET_AC1), base_statements=())
    assert [(d.kind, d.label) for d in drift] == [
        (EnumCriteriaDriftKind.RESTATED, "AC1")
    ]
