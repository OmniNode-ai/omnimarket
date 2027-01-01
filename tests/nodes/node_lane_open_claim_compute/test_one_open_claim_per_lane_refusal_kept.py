# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A CLAIM the one-open-claim rule refused stays refused when the same request comes again (OMN-28694)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

import pytest

from omnimarket.handlers.ledger_row_grammar import parse_row
from omnimarket.models.model_lane_open_claim import ModelLaneHistoryFact
from omnimarket.models.work_ledger_append import (
    EnumLedgerAppendMode,
    ModelBusAppend,
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_lane_open_claim_compute.handlers import (
    HandlerLaneOpenClaimCompletionCompute,
    HandlerLaneOpenClaimCompute,
    HandlerLaneOpenClaimHistoryCompute,
    HandlerLaneOpenClaimPlanCompute,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters import (
    InMemoryBusLedgerJudge,
    InMemoryBusLedgerStore,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.database_flip import (
    REQUEST_LOOKUP_ROWS,
)
from omnimarket.nodes.node_work_ledger_append_effect.adapters.request_index import (
    RequestIndex,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.handler_work_ledger_append_effect import (
    LANE_OPEN_CLAIM_PROTOCOL,
    REFUSALS_LANE,
    HandlerWorkLedgerAppendEffect,
    refusal_row,
)
from omnimarket.nodes.node_work_ledger_append_effect.handlers.ledger_flip_fence import (
    LedgerFlipFence,
)
from omnimarket.nodes.node_work_ledger_append_effect.local_serve import (
    NoLedgerFile,
    load_append_if_absent_policy,
)
from omnimarket.nodes.node_work_ledger_append_effect.protocols.bus_ledger_store import (
    LedgerStoreRecordError,
)
from omnimarket.protocols.protocol_lane_open_claim import (
    ProtocolLaneOpenClaimCompletion,
    ProtocolLaneOpenClaimHistory,
    ProtocolLaneOpenClaimPlan,
)
from tests.nodes.node_lane_open_claim_compute.one_open_claim_per_lane_rows import (
    claim_row,
    new_lane,
    terminal_row,
)

pytestmark = pytest.mark.unit

_SERVICES: dict[type, object] = {
    LANE_OPEN_CLAIM_PROTOCOL: HandlerLaneOpenClaimCompute(),
    ProtocolLaneOpenClaimPlan: HandlerLaneOpenClaimPlanCompute(),
    ProtocolLaneOpenClaimHistory: HandlerLaneOpenClaimHistoryCompute(),
    ProtocolLaneOpenClaimCompletion: HandlerLaneOpenClaimCompletionCompute(),
}
_Send = Callable[..., ModelWorkLedgerAppendReceipt]


class _HandedOn:
    def __init__(self) -> None:
        self.landed: list[ModelBusAppend] = []

    def accepted(self, landed: ModelBusAppend) -> None:
        self.landed.append(landed)


def _sender(
    store: InMemoryBusLedgerStore,
    judge: InMemoryBusLedgerJudge | None = None,
    sink: Any = None,
    recorder: Any = None,
) -> _Send:
    handler = HandlerWorkLedgerAppendEffect(
        None,
        NoLedgerFile(),
        "h1",
        writer_principals=("developer", "other"),
        append_if_absent=load_append_if_absent_policy(),
        fence=LedgerFlipFence(EnumLedgerAppendMode.BUS),
        bus_store=store,
        bus_judge=judge or InMemoryBusLedgerJudge(),
        bus_accepted=sink,
        acceptance_recorder=recorder,
    )
    handler.bind_lane_open_claim(
        SimpleNamespace(get_service=_SERVICES.__getitem__), lambda: "refuse"
    )

    def send(
        request_id: UUID, *rows: str, principal: str = "developer"
    ) -> ModelWorkLedgerAppendReceipt:
        return handler.handle(
            ModelWorkLedgerAppendRequest(
                request_id=request_id,
                rows="\n".join(rows).replace("{req}", str(request_id)),
                requested_by_lane="lane",
                requesting_host="lab-host",
                requested_at=datetime.now(UTC),
            ),
            writer_principal=principal,
        )

    return send


_FIRST, _SECOND, _THIRD = "rlane-a-1", "rlane-a-2", "rlane-a-3"
_T1, _T2, _T3 = "2026-12-01T10:00:00Z", "2026-12-01T10:05:00Z", "2026-12-01T10:10:00Z"


def _held_then_refused(
    send: _Send, lane: str
) -> tuple[UUID, str, ModelWorkLedgerAppendReceipt]:
    assert send(uuid4(), claim_row(lane, _FIRST, _T1)).status == "accepted"
    request_id, row = uuid4(), claim_row(lane, _SECOND, _T2)
    refused = send(request_id, row)
    assert refused.status == "refused"
    assert "no CLAIM was written" in refused.message
    return request_id, row, refused


def _close(send: _Send, lane: str) -> None:
    assert send(uuid4(), terminal_row(lane, _FIRST, _T3, _T1)).status == "accepted"


def _kept(store: InMemoryBusLedgerStore) -> list[str]:
    return [line for line in store.text().splitlines() if REFUSALS_LANE in line]


@pytest.mark.parametrize("new_handler", [False, True])
def test_refused_claim_repeated_after_the_holder_closed_stays_refused(
    new_handler: bool,
) -> None:
    store, sink, lane = InMemoryBusLedgerStore(), _HandedOn(), new_lane()
    send = _sender(store, sink=sink)
    request_id, row, refused = _held_then_refused(send, lane)
    _close(send, lane)
    again = (_sender(store, sink=sink) if new_handler else send)(request_id, row)
    assert (again.status, again.exit_code, again.message) == (
        "refused",
        65,
        refused.message,
    )
    assert len(_kept(store)) == 1
    # Handed on when it landed and again with the repeat, like the rows of an accepted request.
    assert [x.request_id for x in sink.landed].count(request_id) == 2


def test_kept_refusal_is_no_claim_and_leaves_the_lane_alone() -> None:
    store, lane = InMemoryBusLedgerStore(), new_lane()
    send = _sender(store)
    assert send(uuid4(), claim_row(lane, _FIRST, _T1)).status == "accepted"
    before = store.lane_history((lane,))
    request_id = uuid4()
    assert send(request_id, claim_row(lane, _SECOND, _T2)).status == "refused"
    assert store.lane_history((lane,)) == before
    row = parse_row(_kept(store)[0])
    assert row is not None
    assert (row.stamp, row.row_type, row.value("lane")) == (
        _T2,
        "STATUS",
        REFUSALS_LANE,
    )
    assert (row.value("target_lane"), row.value("attempted_run")) == (lane, _SECOND)
    assert (row.value("principal"), row.value("ticket")) == ("developer", "OMN-1")
    assert row.value("req") == str(request_id)
    _close(send, lane)
    assert send(uuid4(), claim_row(lane, _THIRD, _T3)).status == "accepted"


def test_other_rows_under_the_refused_request_id_are_refused_as_a_clash() -> None:
    store, lane = InMemoryBusLedgerStore(), new_lane()
    send = _sender(store)
    request_id, row, _ = _held_then_refused(send, lane)
    _close(send, lane)
    other_run = send(request_id, claim_row(lane, _THIRD, _T2))
    other_writer = send(request_id, row, principal="other")
    for answer in (other_run, other_writer):
        assert answer.status == "refused"
        assert "different rows or principal" in answer.message
    assert len(_kept(store)) == 1


def test_batch_keeps_the_claim_that_was_refused_and_binds_every_row() -> None:
    store, free, held = InMemoryBusLedgerStore(), new_lane(), new_lane()
    send = _sender(store)
    assert send(uuid4(), claim_row(held, _FIRST, _T1)).status == "accepted"
    request_id = uuid4()
    batch = (
        claim_row(free, "rlane-b-1", _T2, ticket="OMN-2"),
        claim_row(held, _SECOND, _T3, ticket="OMN-3"),
    )
    refused = send(request_id, *batch)
    assert refused.status == "refused"
    row = parse_row(_kept(store)[0])
    assert row is not None
    assert (row.value("target_lane"), row.value("attempted_run")) == (held, _SECOND)
    assert (row.value("ticket"), row.stamp) == ("OMN-3", _T3)
    assert store.lane_history((free,)) == ()
    assert send(request_id, *batch).message == refused.message
    only_the_refused_one = send(request_id, batch[1])
    assert "different rows or principal" in only_the_refused_one.message
    assert len(_kept(store)) == 1


def test_refusal_of_the_judge_leaves_no_row() -> None:
    store = InMemoryBusLedgerStore()
    send = _sender(store, InMemoryBusLedgerJudge(refuse="no"))
    assert send(uuid4(), claim_row(new_lane(), _FIRST, _T1)).status == "refused"
    assert store.text() == ""


def test_history_that_could_not_be_read_is_not_kept() -> None:
    class Unread(InMemoryBusLedgerStore):
        broken = True

        def lane_history(
            self, lanes: Sequence[str]
        ) -> tuple[ModelLaneHistoryFact, ...]:
            if self.broken:
                raise LedgerStoreRecordError("a row without a time")
            return super().lane_history(lanes)

    store = Unread()
    send = _sender(store)
    request_id, row = uuid4(), claim_row(new_lane(), _FIRST, _T1)
    unread = send(request_id, row)
    assert (unread.status, store.text()) == ("refused", "")
    assert "nothing was written" in unread.message
    store.broken = False
    assert send(request_id, row).status == "accepted"


def test_kept_refusal_is_no_acceptance() -> None:
    recorded: list[UUID] = []
    recorder = SimpleNamespace(record=lambda row: recorded.append(row.request_id))
    send = _sender(InMemoryBusLedgerStore(), recorder=recorder)
    request_id, row, _ = _held_then_refused(send, new_lane())
    send(request_id, row)
    assert len(recorded) == 1
    assert request_id not in recorded


def test_refusal_text_with_newline_and_pipe_stays_one_row() -> None:
    claim = parse_row(claim_row("lane-a", None, _T1))
    assert claim is not None
    text = refusal_row(claim, "d" * 64, "req=1", "one\ntwo | lane=lane-a | three")
    assert len(text.splitlines()) == 1
    row = parse_row(text)
    assert row is not None
    assert row.value("lane") == REFUSALS_LANE
    assert row.value("attempted_run") is None
    assert row.cells[-1].strip() == "REFUSED one two / lane=lane-a / three"


def test_kept_refusal_is_found_within_the_lookup_span_and_not_after_it() -> None:
    """The limit every request has: a repeat that comes later than the span is judged as a new one."""
    index = RequestIndex(REQUEST_LOOKUP_ROWS)
    index.extend([(1, ["refused"]), (REQUEST_LOOKUP_ROWS, ["other"])])
    assert index.sequences("refused") == [1]
    index.extend([(REQUEST_LOOKUP_ROWS + 1, ["other"])])
    assert index.sequences("refused") == []
