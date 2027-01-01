# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The record carries the orders of this change only, and an unread order source is never an empty one."""

from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest

from omnimarket.events.pr_state import EnumPrState
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.rsd_delivery.model_evidence_reading import ReadingState
from omnimarket.models.rsd_delivery.model_evidence_standing_orders import (
    ModelStandingOrder,
    StandingOrderKind,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_rsd_delivery_evidence import (
    HandlerRsdDeliveryEvidence,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_request import (
    ModelRsdDeliveryEvidenceRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_rsd_delivery_evidence_result import (
    ModelRsdDeliveryEvidenceResult,
)

pytestmark = pytest.mark.unit

_AT = datetime(2026, 12, 30, tzinfo=UTC)
_REPO = "example/project"


def _order(source_id: str, **change: Any) -> ModelStandingOrder:
    values: dict[str, Any] = {
        "repo": _REPO,
        "number": 17,
        "source_revision": "r1",
        "source_id": source_id,
        "kind": StandingOrderKind.stay_draft,
        "text": "keep it a draft",
        "given_at": _AT,
        "revoked": False,
    }
    return ModelStandingOrder(**{**values, **change})


def _answer(ports: Mock) -> ModelRsdDeliveryEvidenceResult:
    ports.draft_guard_steps = ("Refuse a draft",)
    calls = list(ports.gateway.read.side_effect)
    calls[-1] = calls[0]
    ports.gateway.read.side_effect = calls
    ports.project.side_effect = None
    ports.project.return_value = ModelPrStateRow(
        repo=_REPO,
        pr_number=17,
        state=EnumPrState.OPEN,
        head_sha="a" * 40,
        base="dev",
        head_ref="feature",
        title="OMN-123",
        draft=False,
        author="writer",
        author_is_bot=False,
        labels=(),
        armed=False,
        queued=False,
        watcher_class="observer",
        required_verdict="GREEN",
        red_contexts=(),
        pending_contexts=(),
        ci_read_at=_AT.isoformat(),
        merged_at="",
        observed_at=_AT,
    )
    container = Mock(get_service=Mock(return_value=ports))
    return HandlerRsdDeliveryEvidence(container).handle(
        ModelRsdDeliveryEvidenceRequest(
            repo=_REPO, number=17, correlation_id=UUID(int=41)
        )
    )


def test_standing_orders_of_this_change_are_kept_in_order(
    evidence_ports: Mock,
) -> None:
    first = _order("one")
    revoked = _order("two", revoked=True, kind=StandingOrderKind.needs_key)
    other_repo = _order("three", repo="example/other")
    other_number = _order("four", number=18)
    last = _order("five")
    evidence_ports.standing_orders.all_orders.return_value = (
        first,
        other_repo,
        revoked,
        other_number,
        last,
    )
    result = _answer(evidence_ports)
    assert result.record is not None
    kept = result.record.standing_orders
    assert kept.orders == (first, revoked, last)
    assert kept.source.state is ReadingState.read
    evidence_ports.standing_orders.all_orders.assert_called_once_with()
    assert "standing_orders" in [source.name for source in result.sources]


def test_no_order_of_this_change_is_an_empty_answer(evidence_ports: Mock) -> None:
    evidence_ports.standing_orders.all_orders.return_value = (_order("one", number=18),)
    result = _answer(evidence_ports)
    assert result.record is not None
    assert result.record.standing_orders.orders == ()
    assert result.record.standing_orders.source.state is ReadingState.read


def _unread(ports: Mock, error: str) -> None:
    result = _answer(ports)
    assert result.record is not None
    assert result.record.standing_orders.orders is None
    source = result.record.standing_orders.source
    assert source.state is ReadingState.not_read
    assert source.error == error
    named = {item.name: item.reading for item in result.sources}
    assert named["standing_orders"].state is ReadingState.not_read


def test_a_failed_order_source_is_not_read(evidence_ports: Mock) -> None:
    evidence_ports.standing_orders.all_orders.side_effect = TimeoutError("private")
    _unread(evidence_ports, "TimeoutError")


def test_an_unbound_order_source_is_not_read(evidence_ports: Mock) -> None:
    evidence_ports.standing_orders = None
    _unread(evidence_ports, "standing_orders_unbound")


def test_an_order_source_that_answers_nothing_is_not_read(
    evidence_ports: Mock,
) -> None:
    evidence_ports.standing_orders.all_orders.return_value = None
    _unread(evidence_ports, "missing_result")


@pytest.mark.parametrize("answer", [[], (object(),)])
def test_an_untyped_order_answer_is_not_read(
    evidence_ports: Mock, answer: object
) -> None:
    evidence_ports.standing_orders.all_orders.return_value = answer
    _unread(evidence_ports, "unexpected_port_reply")


@pytest.mark.parametrize("number", [17, 18])
def test_two_orders_with_one_source_id_are_not_read(
    evidence_ports: Mock, number: int
) -> None:
    evidence_ports.standing_orders.all_orders.return_value = (
        _order("one", number=number),
        _order("one", number=number, text="the corrected text"),
    )
    _unread(evidence_ports, "standing_orders_repeated_source_id")
