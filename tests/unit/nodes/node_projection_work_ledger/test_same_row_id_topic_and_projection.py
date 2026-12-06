# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One appended row carries one row_id on the accepted-row topic and in the projection (OMN-25630, L12, AC4).

Hosted half of the integrated readback: the emit node publishes the row on the accepted-row topic, the projection
writer folds that payload, and the stored row_id is the topic event's row_id. The dev-runtime readback itself runs on
a lab host and is bound to the local Done gate, not here. Failing control: a different row carries a different row_id.
"""

from __future__ import annotations

import pytest

from omnimarket.events.model_ledger_row_event import work_ledger_row_id
from omnimarket.nodes.node_event_emit_effect.models.model_emit_request import (
    ModelEmitRequest,
)
from omnimarket.nodes.node_event_emit_effect.models.model_emit_result import (
    ModelEmitResult,
)
from omnimarket.nodes.node_projection_work_ledger.contract_topics import (
    TOPIC_ACCEPTED_ROW,
)
from omnimarket.nodes.node_work_ledger_emit_effect.handlers.handler_work_ledger_emit import (
    ACCEPTED_ROW_EVENT_TYPE,
    HandlerWorkLedgerEmit,
)
from omnimarket.nodes.node_work_ledger_emit_effect.models.model_work_ledger_emit_request import (
    ModelWorkLedgerEmitRequest,
)
from tests.helpers.work_ledger_open_gate import OPEN_JUDGE_GATE
from tests.unit.nodes.node_projection_work_ledger.test_work_ledger_writer import (
    CLAIM,
    _FakeDb,
    _writer,
)

pytestmark = pytest.mark.unit

OTHER = CLAIM.replace("lane=alpha", "lane=beta")


class _Recorder:
    def __init__(self) -> None:
        self.requests: list[ModelEmitRequest] = []

    def handle(self, request: ModelEmitRequest) -> ModelEmitResult:
        self.requests.append(request)
        return ModelEmitResult(event_id=request.event_id, published=True)


def _projected_row_id(row: str) -> tuple[str, str]:
    recorder = _Recorder()
    HandlerWorkLedgerEmit(judge_gate=OPEN_JUDGE_GATE, emitter=recorder).handle(
        ModelWorkLedgerEmitRequest(row=row, ledger_seq=7)
    )
    accepted = next(
        r for r in recorder.requests if r.event_type == ACCEPTED_ROW_EVENT_TYPE
    )
    db = _FakeDb()
    _writer(db).handle({**accepted.payload, "_topic": TOPIC_ACCEPTED_ROW})
    return str(accepted.payload["row_id"]), str(db.statements[0][1][0])


def test_same_row_id_the_topic_event_and_the_projection_row_agree() -> None:
    topic_id, stored_id = _projected_row_id(CLAIM)
    assert topic_id == stored_id == work_ledger_row_id(CLAIM)


def test_same_row_id_failing_control_a_different_row_has_a_different_id() -> None:
    first, _ = _projected_row_id(CLAIM)
    second, stored = _projected_row_id(OTHER)
    assert first != second
    assert stored == second
