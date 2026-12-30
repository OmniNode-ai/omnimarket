# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A running Done write holds back no write to another ticket (OMN-26927).

A Done write runs the done gate's verifier inside its call. Under one write lock every
comment, criterion edit, create and transition waited for that run.
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any
from uuid import uuid4

import pytest
from omnibase_core.models.ticket.model_done_write_decision import (
    ModelDoneWriteDecision,
)
from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteRefusedError

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteFailed,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)

pytestmark = pytest.mark.unit

# How long a step may take before the test calls it stuck. Nothing here waits on I/O.
_STUCK_AFTER_S = 5.0
# How long a write that must not start is given to start.
_SETTLE_S = 0.2


def _request(operation: EnumTicketOperation, **fields: Any) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": operation,
            "correlation_id": uuid4(),
            "idempotency_key": f"{operation.value}-{uuid4().hex}",
            "requested_by_lane": "lane-a",
            **fields,
        }
    )


def _done(ticket_id: str = "OMN-1", **fields: Any) -> ModelTicketWriteRequest:
    return _request(
        EnumTicketOperation.TRANSITION, ticket_id=ticket_id, state="Done", **fields
    )


def _comment(ticket_id: str, **fields: Any) -> ModelTicketWriteRequest:
    return _request(
        EnumTicketOperation.COMMENT, ticket_id=ticket_id, **{"body": "x", **fields}
    )


class _SlowVerifier:
    """A core whose Done writes stay inside ``handle`` until the test releases them.

    A write whose body is ``hold`` also stays there until the test sets ``hold``.
    """

    def __init__(self, *, refuses: bool = False) -> None:
        self.refuses = refuses
        self.release = threading.Event()
        self.hold = threading.Event()
        self.entered = threading.Semaphore(0)
        self.ran: list[tuple[str, str]] = []

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        ticket = str(request.ticket_id)
        self.ran.append((request.state or request.operation.value, ticket))
        if request.state == "Done":
            self.entered.release()
            assert self.release.wait(_STUCK_AFTER_S * 2)
            if self.refuses:
                raise DoneWriteRefusedError(
                    ticket, ModelDoneWriteDecision(allowed=False, reason="AC1 failed")
                )
        if request.body == "hold":
            self.entered.release()
            assert self.hold.wait(_STUCK_AFTER_S * 2)
        return ModelCreateTicketResult(
            status="transitioned" if request.state else "commented",
            operation=request.operation,
            ticket_id=ticket,
            team=request.team,
        )


def _node(core: _SlowVerifier) -> HandlerLinearTicketWriteEffect:
    return HandlerLinearTicketWriteEffect(handler_factory=lambda _lane: core)


async def _entered(core: _SlowVerifier) -> bool:
    return await asyncio.to_thread(core.entered.acquire, True, _STUCK_AFTER_S)


@pytest.mark.parametrize(
    "other",
    [
        _comment("OMN-2"),
        _request(EnumTicketOperation.TRANSITION, ticket_id="OMN-2", state="Canceled"),
    ],
    ids=["comment", "transition"],
)
async def test_a_write_to_another_ticket_completes_while_a_done_write_runs(
    other: ModelTicketWriteRequest,
) -> None:
    core = _SlowVerifier()
    node = _node(core)
    done = asyncio.create_task(node.handle(_done()))
    try:
        assert await _entered(core)
        written = await asyncio.wait_for(node.handle(other), _STUCK_AFTER_S)
        assert isinstance(written, ModelTicketWriteCompleted), written
        assert not done.done()
    finally:
        core.release.set()
    assert isinstance(await done, ModelTicketWriteCompleted)


async def test_writes_to_the_same_ticket_keep_their_order() -> None:
    core = _SlowVerifier()
    node = _node(core)
    done = asyncio.create_task(node.handle(_done()))
    assert await _entered(core)
    comment = asyncio.create_task(node.handle(_comment("OMN-1")))
    # The node has the held comment before the other ticket's write arrives.
    await asyncio.sleep(_SETTLE_S)
    try:
        # A write held for its ticket holds no lock that another ticket needs.
        await asyncio.wait_for(node.handle(_comment("OMN-2")), _STUCK_AFTER_S)
        assert core.ran == [("Done", "OMN-1"), ("comment", "OMN-2")]
        assert not comment.done()
    finally:
        core.release.set()
    await asyncio.gather(done, comment)
    assert core.ran[-1] == ("comment", "OMN-1")


async def test_done_writes_run_the_verifier_one_at_a_time() -> None:
    core = _SlowVerifier()
    node = _node(core)
    first = asyncio.create_task(node.handle(_done("OMN-1")))
    assert await _entered(core)
    second = asyncio.create_task(node.handle(_done("OMN-2")))
    try:
        await asyncio.sleep(_SETTLE_S)
        assert core.ran == [("Done", "OMN-1")]
    finally:
        core.release.set()
    await asyncio.gather(first, second)
    assert core.ran == [("Done", "OMN-1"), ("Done", "OMN-2")]


@pytest.mark.parametrize("refuses", [False, True], ids=["passing", "refused"])
async def test_a_second_done_write_joins_the_one_in_flight(refuses: bool) -> None:
    core = _SlowVerifier(refuses=refuses)
    node = _node(core)
    first_request, second_request = _done(), _done(requested_by_lane="lane-b")
    first = asyncio.create_task(node.handle(first_request))
    assert await _entered(core)
    second = asyncio.create_task(node.handle(second_request))
    await asyncio.sleep(_SETTLE_S)
    core.release.set()
    answers = await asyncio.gather(first, second)

    assert core.ran == [("Done", "OMN-1")]
    kind = ModelTicketWriteFailed if refuses else ModelTicketWriteCompleted
    assert all(isinstance(answer, kind) for answer in answers), answers
    joined = answers[1]
    assert not isinstance(joined, tuple)
    assert joined.correlation_id == second_request.correlation_id
    assert joined.idempotency_key == second_request.idempotency_key
    assert joined.requested_by_lane == "lane-b"
    if isinstance(joined, ModelTicketWriteCompleted):
        assert joined.replayed


async def test_a_done_write_after_a_reopen_runs_its_own_verifier() -> None:
    core = _SlowVerifier()
    node = _node(core)
    reopen = _request(
        EnumTicketOperation.TRANSITION, ticket_id="OMN-1", state="In Progress"
    )
    first = asyncio.create_task(node.handle(_done()))
    assert await _entered(core)
    later = [asyncio.create_task(node.handle(request)) for request in (reopen, _done())]
    await asyncio.sleep(_SETTLE_S)
    core.release.set()
    await asyncio.gather(first, *later)
    assert [state for state, _ in core.ran] == ["Done", "In Progress", "Done"]


async def test_one_key_on_two_tickets_is_still_a_conflict() -> None:
    core = _SlowVerifier()
    node = _node(core)
    first = asyncio.create_task(node.handle(_done("OMN-1", idempotency_key="same")))
    assert await _entered(core)
    second = asyncio.create_task(node.handle(_done("OMN-2", idempotency_key="same")))
    await asyncio.sleep(_SETTLE_S)
    core.release.set()
    await first
    conflict = await second
    assert isinstance(conflict, ModelTicketWriteFailed)
    assert conflict.reason == "idempotency_conflict"
    assert core.ran == [("Done", "OMN-1")]


async def test_a_done_write_keeps_its_place_between_writes_to_its_ticket() -> None:
    core = _SlowVerifier()
    node = _node(core)
    before = asyncio.create_task(node.handle(_comment("OMN-1", body="hold")))
    assert await _entered(core)
    done = asyncio.create_task(node.handle(_done()))
    after: asyncio.Task[Any] | None = None
    try:
        await asyncio.sleep(_SETTLE_S)
        assert core.ran == [("comment", "OMN-1")]
        core.hold.set()
        assert await _entered(core)
        # The earlier comment is finished; the Done write is still the newest.
        after = asyncio.create_task(node.handle(_comment("OMN-1")))
        await asyncio.sleep(_SETTLE_S)
        assert core.ran == [("comment", "OMN-1"), ("Done", "OMN-1")]
    finally:
        core.hold.set()
        core.release.set()
    assert after is not None
    await asyncio.gather(before, done, after)
    assert core.ran[-1] == ("comment", "OMN-1")


async def test_other_writes_still_run_one_at_a_time() -> None:
    core = _SlowVerifier()
    node = _node(core)
    first = asyncio.create_task(node.handle(_comment("OMN-1", body="hold")))
    assert await _entered(core)
    second = asyncio.create_task(node.handle(_comment("OMN-2")))
    try:
        await asyncio.sleep(_SETTLE_S)
        assert core.ran == [("comment", "OMN-1")]
    finally:
        core.hold.set()
    await asyncio.gather(first, second)
    assert core.ran == [("comment", "OMN-1"), ("comment", "OMN-2")]


@pytest.mark.parametrize("refuses", [False, True], ids=["passing", "refused"])
async def test_a_done_write_after_a_finished_one_runs_the_verifier_again(
    refuses: bool,
) -> None:
    core = _SlowVerifier(refuses=refuses)
    core.release.set()
    node = _node(core)
    await node.handle(_done())
    again = await node.handle(_done())
    assert core.ran == [("Done", "OMN-1"), ("Done", "OMN-1")]
    assert not isinstance(again, tuple)
    if isinstance(again, ModelTicketWriteCompleted):
        assert not again.replayed


async def test_a_comment_does_not_stop_a_repeat_from_joining() -> None:
    core = _SlowVerifier()
    node = _node(core)
    first = asyncio.create_task(node.handle(_done()))
    assert await _entered(core)
    later = [
        asyncio.create_task(node.handle(request))
        for request in (_comment("OMN-1"), _done())
    ]
    await asyncio.sleep(_SETTLE_S)
    core.release.set()
    await asyncio.gather(first, *later)
    assert [state for state, _ in core.ran] == ["Done", "comment"]


async def test_a_repeat_joins_only_the_done_write_that_asked_the_same() -> None:
    core = _SlowVerifier()
    node = _node(core)
    first = asyncio.create_task(node.handle(_done()))
    assert await _entered(core)
    other = asyncio.create_task(node.handle(_done(body="hold")))
    repeat: asyncio.Task[Any] | None = None
    try:
        await asyncio.sleep(_SETTLE_S)
        core.release.set()
        # The first run is finished and the one that asked something else runs.
        assert await _entered(core)
        repeat = asyncio.create_task(node.handle(_done(body="hold")))
        await asyncio.sleep(_SETTLE_S)
    finally:
        core.release.set()
        core.hold.set()
    assert repeat is not None
    answers = await asyncio.gather(first, other, repeat)
    assert core.ran == [("Done", "OMN-1"), ("Done", "OMN-1")]
    joined = answers[2]
    assert isinstance(joined, ModelTicketWriteCompleted), joined
    assert joined.replayed


async def test_another_transition_under_a_running_done_writes_key_conflicts() -> None:
    core = _SlowVerifier()
    node = _node(core)
    first = asyncio.create_task(node.handle(_done("OMN-1", idempotency_key="same")))
    assert await _entered(core)
    cancel = _request(
        EnumTicketOperation.TRANSITION,
        ticket_id="OMN-2",
        state="Canceled",
        idempotency_key="same",
    )
    second = asyncio.create_task(node.handle(cancel))
    await asyncio.sleep(_SETTLE_S)
    core.release.set()
    await first
    conflict = await second
    assert isinstance(conflict, ModelTicketWriteFailed), conflict
    assert conflict.reason == "idempotency_conflict"
    assert core.ran == [("Done", "OMN-1")]
