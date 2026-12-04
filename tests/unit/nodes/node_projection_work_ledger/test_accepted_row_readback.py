# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One appended row is read from the accepted-row topic and from the projection with the same row_id (OMN-25630, AC4).

In-process stand-in for the dev-runtime readback: the emit handler publishes one judged row, the accepted-row event it
published is the topic's content, and the rebuild folds that topic into the table the projection holds. The row_id read
from the topic and from the table is the one the row's text derives. The readback on the dev runtime itself is a
separate run (see the PR's post-merge line).
"""

from __future__ import annotations

import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.models.model_work_ledger_accepted_row import ModelAcceptedRowEvent
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_result import (
    ModelEmitResult,
)
from omnimarket.nodes.node_work_ledger_emit_effect.handlers.handler_work_ledger_emit import (
    ACCEPTED_ROW_EVENT_TYPE,
    HandlerWorkLedgerEmit,
)
from omnimarket.nodes.node_work_ledger_emit_effect.models.model_work_ledger_emit_request import (
    ModelWorkLedgerEmitRequest,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.logic.work_ledger_rebuild import (
    WorkLedgerRebuild,
)
from omnimarket.nodes.node_work_ledger_reducer_compute.models.model_work_ledger_rebuild import (
    ModelRebuildRequest,
)
from tests.helpers.work_ledger_open_gate import OPEN_JUDGE_GATE

pytestmark = pytest.mark.unit

ROW = "2026-09-28T10:00:00Z | CLAIM | lane=alpha | ticket=OMN-1 | est ~1 lane-hours; displaces x; (OMN-1) | work"


class _Topic:
    """The emit handler's emitter: keeps every request it was handed, as the broker would keep the events."""

    def __init__(self) -> None:
        self.requests: list[ModelEmitRequest] = []

    def handle(self, request: ModelEmitRequest) -> ModelEmitResult:
        self.requests.append(request)
        return ModelEmitResult(event_id=request.event_id, published=True)


def _append(row: str, seq: int) -> _Topic:
    topic = _Topic()
    HandlerWorkLedgerEmit(judge_gate=OPEN_JUDGE_GATE, emitter=topic).handle(
        ModelWorkLedgerEmitRequest(row=row, ledger_seq=seq)
    )
    return topic


def test_accepted_row_readback_the_topic_and_the_projection_carry_the_same_row_id() -> (
    None
):
    topic = _append(ROW, 1)
    on_topic = tuple(
        ModelAcceptedRowEvent.model_validate(r.payload)
        for r in topic.requests
        if r.event_type == ACCEPTED_ROW_EVENT_TYPE
    )
    assert len(on_topic) == 1
    table = WorkLedgerRebuild().handle(ModelRebuildRequest(events=on_topic)).rebuilt
    assert [r.row_id for r in table.rows] == [on_topic[0].row_id]
    assert on_topic[0].row_id == work_ledger_row_id(ROW)


def test_accepted_row_readback_failing_control_an_unsequenced_row_is_on_neither() -> (
    None
):
    topic = _topic_of_unsequenced_row()
    assert not [r for r in topic.requests if r.event_type == ACCEPTED_ROW_EVENT_TYPE]


def _topic_of_unsequenced_row() -> _Topic:
    topic = _Topic()
    HandlerWorkLedgerEmit(judge_gate=OPEN_JUDGE_GATE, emitter=topic).handle(
        ModelWorkLedgerEmitRequest(row=ROW)
    )
    return topic
