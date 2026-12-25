# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done write slower than the caller's wait is retried once and answered once (OMN-26927).

The fake bus consumes one ticket command at a time, as the Kafka consumer does, and
runs it through the real write handler. The verifier is held until the caller has
sent the transition a second time, so the first wait always ends with no terminal.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.models.ticket.model_done_write_decision import ModelDoneWriteDecision
from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteRefusedError

import omnimarket.delegated_test_loop.lane_bus as lane_bus
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.ticket import ticket_cli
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
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_bus_call import (
    bus_ticket_call,
)
from omnimarket.nodes.node_ticket_closer_scheduled_effect.handlers.ticket_done_writer import (
    BusTicketDoneWriter,
)

pytestmark = pytest.mark.unit

_WAIT_S = 1.0
_STUCK_AFTER_S = 10.0


class SlowVerifierCore:
    """The guarded ticket core: a Done write stays inside the verifier until released."""

    def __init__(self, *, refuse: bool = False) -> None:
        self.release = threading.Event()
        self.verifier_runs = 0
        self._refuse = refuse

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        if request.operation is EnumTicketOperation.TRANSITION:
            self.verifier_runs += 1
            assert self.release.wait(_STUCK_AFTER_S)
            if self._refuse:
                raise DoneWriteRefusedError(
                    request.ticket_id,
                    ModelDoneWriteDecision(allowed=False, reason="AC1 failed"),
                )
        return ModelCreateTicketResult(
            operation=request.operation,
            status="transitioned",
            ticket_id=request.ticket_id,
        )


@dataclass
class _Message:
    value: bytes
    partition: int = 0
    offset: str = "1"


class SerialBus:
    """One consumer, one command at a time, the real handler behind it."""

    def __init__(self, core: SlowVerifierCore, *, release_on_resend: bool) -> None:
        self.core = core
        self.handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _: core)
        self.transitions: list[ModelTicketWriteRequest] = []
        self.published = 0
        self._release_on_resend = release_on_resend
        self._callbacks: dict[str, list[Callable[[_Message], Awaitable[None]]]] = {}
        self._queue: asyncio.Queue[ModelTicketWriteRequest] = asyncio.Queue()

    async def subscribe(self, topic: str, *_: object, **__: object) -> None:
        raise AssertionError(f"a ticket call joined a consumer group on {topic}")

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[_Message], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        self._callbacks.setdefault(topic, []).append(on_message)

        async def unsubscribe() -> None:
            self._callbacks[topic].remove(on_message)

        return unsubscribe

    async def publish(
        self, topic: str, key: bytes, value: bytes, headers: object = None
    ) -> None:
        envelope = ModelEventEnvelope[dict[str, object]].model_validate_json(value)
        command = ModelTicketWriteRequest.model_validate(envelope.payload)
        self.published += 1
        self._queue.put_nowait(command)
        if command.operation is EnumTicketOperation.TRANSITION:
            self.transitions.append(command)
            if self._release_on_resend and len(self.transitions) > 1:
                self.core.release.set()

    async def consume(self) -> None:
        topics = ticket_cli.load_ticket_topics()
        while True:
            command = await self._queue.get()
            answer = await self.handler.handle(command)
            assert isinstance(
                answer, ModelTicketWriteCompleted | ModelTicketWriteFailed
            )
            topic = (
                topics.failure
                if isinstance(answer, ModelTicketWriteFailed)
                else topics.success
            )
            raw = {
                "correlation_id": str(answer.correlation_id),
                "payload": answer.model_dump(mode="json"),
            }
            for callback in list(self._callbacks.get(topic, [])):
                await callback(_Message(json.dumps(raw).encode()))


@contextlib.asynccontextmanager
async def _consuming(bus: SerialBus) -> AsyncIterator[SerialBus]:
    # Each closer call runs its own event loop, and a queue belongs to one.
    bus._queue = asyncio.Queue()
    consumer = asyncio.create_task(bus.consume())
    try:
        yield bus
    finally:
        # Free a held verifier thread before its loop closes, never before a
        # transition is in it: the closer's comment uses a bus of its own.
        if bus.transitions:
            bus.core.release.set()
        consumer.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await consumer


def _closer_writer(
    monkeypatch: pytest.MonkeyPatch, bus: SerialBus
) -> BusTicketDoneWriter:
    @contextlib.asynccontextmanager
    async def opener(
        *,
        bus: str,
        lane: str,
        kafka_bootstrap: str | None,
        workspace: Path | None,
    ) -> AsyncIterator[object]:
        async with _consuming(serial) as opened:
            yield opened

    serial = bus
    monkeypatch.setattr(lane_bus, "open_lab_run_bus", opener)
    return BusTicketDoneWriter(bus_ticket_call(bus_lane="lane-a", timeout_s=_WAIT_S))


def _mark_done(writer: BusTicketDoneWriter):  # type: ignore[no-untyped-def]
    return writer.mark_done("OMN-1", state="Done", lane="lane-a", evidence="proof")


def test_a_proven_ticket_with_a_slow_verifier_is_done_on_the_one_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = SerialBus(SlowVerifierCore(), release_on_resend=True)

    receipt = _mark_done(_closer_writer(monkeypatch, bus))

    assert receipt.ok, receipt.reason
    assert len(bus.transitions) == 2
    assert bus.transitions[0] == bus.transitions[1]
    assert bus.core.verifier_runs == 1


def test_a_failed_proof_stays_refused_on_the_retry_and_is_verified_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = SerialBus(SlowVerifierCore(refuse=True), release_on_resend=True)

    receipt = _mark_done(_closer_writer(monkeypatch, bus))

    assert not receipt.ok
    assert receipt.reason.startswith("done_write_refused: AC1 failed")
    assert bus.core.verifier_runs == 1


def test_a_transition_with_no_terminal_twice_is_reported_as_no_terminal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bus = SerialBus(SlowVerifierCore(), release_on_resend=False)

    receipt = _mark_done(_closer_writer(monkeypatch, bus))

    assert not receipt.ok
    assert "no_terminal" in receipt.reason
    assert len(bus.transitions) == 2


@pytest.mark.parametrize(
    ("release_on_resend", "exit_code"), [(True, 0), (False, 75)], ids=["late", "never"]
)
def test_onex_ticket_transition_retries_once(
    monkeypatch: pytest.MonkeyPatch, release_on_resend: bool, exit_code: int
) -> None:
    bus = SerialBus(SlowVerifierCore(), release_on_resend=release_on_resend)

    @contextlib.asynccontextmanager
    async def opened(_: object) -> AsyncIterator[SerialBus]:
        async with _consuming(bus):
            yield bus

    monkeypatch.setattr(ticket_cli, "_open_bus", opened)

    result = CliRunner().invoke(
        ticket_cli.ticket_group,
        [
            "transition",
            "OMN-1",
            "--state",
            "Done",
            "--lane",
            "lane-a",
            "--timeout-s",
            str(_WAIT_S),
        ],
    )

    assert result.exit_code == exit_code, result.output
    answer = json.loads(result.stdout.strip().splitlines()[-1])
    assert len(bus.transitions) == 2
    assert bus.core.verifier_runs == 1
    if exit_code:
        assert answer["status"] == "no_terminal"
        assert answer["retried"] is True


def _transition(**changes: object) -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": "transition",
            "ticket_id": "OMN-1",
            "state": "Done",
            "correlation_id": uuid4(),
            "idempotency_key": "key-1",
            "requested_by_lane": "lane-a",
            **changes,
        }
    )


async def test_only_a_transition_is_sent_again() -> None:
    bus = SerialBus(SlowVerifierCore(), release_on_resend=False)
    request = _transition(operation="comment", state="", body="note")

    with pytest.raises(TimeoutError):
        await ScmBusCaller(bus).call_topics(
            topics=ticket_cli.load_ticket_topics(),
            request=request,
            correlation_id=request.correlation_id,
            timeout_s=_WAIT_S,
        )

    assert bus.published == 1


async def test_a_new_attempt_after_a_refusal_runs_the_verifier_again() -> None:
    core = SlowVerifierCore(refuse=True)
    core.release.set()
    handler = HandlerLinearTicketWriteEffect(handler_factory=lambda _: core)
    first = _transition()

    await handler.handle(first)
    await handler.handle(first)
    assert core.verifier_runs == 1

    await handler.handle(_transition())
    assert core.verifier_runs == 2
