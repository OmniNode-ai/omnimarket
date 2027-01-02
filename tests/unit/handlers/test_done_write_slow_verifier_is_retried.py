# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A Done transition with no terminal is reported and sent once more (OMN-26927).

The write node runs the done gate's verifier inside the transition, so a slow verifier can
outlast the caller's wait while the write still goes through. The second send carries the
same idempotency key, so the node answers it from the first run's record.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner, Result
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_core.models.ticket.model_done_write_decision import (
    ModelDoneWriteDecision,
)
from omnibase_infra.handlers.done_write_receipt_guard import DoneWriteRefusedError

import omnimarket.delegated_test_loop.lane_bus as lane_bus
from omnimarket.handlers.ticket import ticket_cli
from omnimarket.models.model_guarded_done import ModelExpectedTicket
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.nodes.node_linear_ticket_write_effect.handlers.handler_linear_ticket_write import (
    HandlerLinearTicketWriteEffect,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    BusTicketCall,
    LinearTicketNode,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import approval_of

pytestmark = pytest.mark.unit

WAIT_S = 1.0
# Longer than one wait, shorter than two.
SLOW_S = 1.5
# Longer than both waits.
STUCK_S = 2.6


class Verifier:
    """The ticket handler under the write node: a transition takes as long as its verifier."""

    def __init__(self, seconds: float, *, refuses: bool = False) -> None:
        self.seconds = seconds
        self.refuses = refuses
        self.transitions = 0

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        if request.operation.value == "transition":
            self.transitions += 1
            time.sleep(self.seconds)
            if self.refuses:
                raise DoneWriteRefusedError(
                    "OMN-1",
                    ModelDoneWriteDecision(allowed=False, reason="AC1 failed"),
                )
        return ModelCreateTicketResult(
            status="transitioned" if request.state else "commented",
            operation=request.operation,
            ticket_id="OMN-1",
            team=request.team,
        )


@dataclass
class Message:
    value: bytes
    partition: int = 0
    offset: str = "1"


class NodeBus:
    """A bus with the real write node behind its command topic."""

    def __init__(self, node: HandlerLinearTicketWriteEffect) -> None:
        self.node = node
        self.callbacks: dict[str, Any] = {}
        self.commands: list[ModelTicketWriteRequest] = []
        self.runs: list[asyncio.Task[None]] = []

    async def subscribe(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a ticket call joins no consumer group")

    async def subscribe_ungrouped(self, topic: str, on_message: Any) -> Any:
        self.callbacks[topic] = on_message

        async def unsubscribe() -> None:
            self.callbacks.pop(topic, None)

        return unsubscribe

    async def publish(
        self, topic: str, key: Any, value: bytes, headers: Any = None
    ) -> None:
        envelope = ModelEventEnvelope[dict[str, Any]].model_validate_json(value)
        command = ModelTicketWriteRequest.model_validate(envelope.payload)
        self.commands.append(command)
        self.runs.append(asyncio.create_task(self._answer(envelope, command)))

    async def _answer(self, envelope: Any, command: ModelTicketWriteRequest) -> None:
        result = await self.node.handle(command)
        assert not isinstance(result, tuple)
        topics = ticket_cli.load_ticket_topics()
        failed = not isinstance(result, ModelTicketWriteCompleted)
        topic = topics.failure if failed else topics.success
        terminal = ModelEventEnvelope(
            payload=result.model_dump(mode="json"),
            parent_envelope_id=envelope.envelope_id,
            correlation_id=command.correlation_id,
        )
        if topic in self.callbacks:
            await self.callbacks[topic](Message(terminal.model_dump_json().encode()))


def bus_over(verifier: Verifier) -> NodeBus:
    return NodeBus(HandlerLinearTicketWriteEffect(handler_factory=lambda _: verifier))


@pytest.fixture
def node_loop() -> Iterator[asyncio.AbstractEventLoop]:
    """The node's own loop: each closer call runs one of its own and then closes it."""
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()
    yield loop
    loop.call_soon_threadsafe(loop.stop)
    thread.join()
    loop.close()


def remote_over(
    bus: NodeBus, loop: asyncio.AbstractEventLoop
) -> Callable[..., contextlib.AbstractAsyncContextManager[Any]]:
    """A caller's view of the node bus: the node answers on its own loop, as a remote one does."""

    class Remote:
        async def subscribe(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("a ticket call joins no consumer group")

        async def subscribe_ungrouped(self, topic: str, on_message: Any) -> Any:
            caller = asyncio.get_running_loop()

            async def relay(message: Message) -> None:
                if not caller.is_closed():
                    asyncio.run_coroutine_threadsafe(on_message(message), caller)

            bus.callbacks[topic] = relay

            async def unsubscribe() -> None:
                bus.callbacks.pop(topic, None)

            return unsubscribe

        async def publish(
            self, topic: str, key: Any, value: bytes, headers: Any = None
        ) -> None:
            asyncio.run_coroutine_threadsafe(bus.publish(topic, key, value), loop)

    @contextlib.asynccontextmanager
    async def opener(
        *, bus: str, lane: str, kafka_bootstrap: str | None, workspace: Path | None
    ) -> AsyncIterator[Remote]:
        yield Remote()

    return opener


def invoke(
    monkeypatch: pytest.MonkeyPatch,
    bus: NodeBus,
    loop: asyncio.AbstractEventLoop,
    operation: list[str] | None = None,
) -> Result:
    remote = remote_over(bus, loop)

    @contextlib.asynccontextmanager
    async def opened(_: object) -> AsyncIterator[Any]:
        async with remote(
            bus="fixture", lane="fixture", kafka_bootstrap=None, workspace=None
        ) as over:
            yield over

    monkeypatch.setattr(ticket_cli, "_open_bus", opened)
    return CliRunner().invoke(
        ticket_cli.ticket_group,
        [
            *(operation or ["transition", "OMN-1", "--state", "Done"]),
            "--lane",
            "lane-a",
            "--timeout-s",
            str(WAIT_S),
        ],
    )


def test_cli_retries_once_and_reads_the_first_runs_completion(
    monkeypatch: pytest.MonkeyPatch, node_loop: asyncio.AbstractEventLoop
) -> None:
    verifier = Verifier(SLOW_S)
    bus = bus_over(verifier)
    result = invoke(monkeypatch, bus, node_loop)
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout.strip())["payload"]["replayed"] is True
    reported = json.loads(result.stderr.strip())
    assert reported["status"] == "no_terminal"
    assert reported["correlation_id"] == str(bus.commands[0].correlation_id)
    assert verifier.transitions == 1
    first, second = bus.commands
    assert first.idempotency_key == second.idempotency_key
    assert first.correlation_id != second.correlation_id


def test_cli_retries_no_more_than_once(
    monkeypatch: pytest.MonkeyPatch, node_loop: asyncio.AbstractEventLoop
) -> None:
    bus = bus_over(Verifier(STUCK_S))
    result = invoke(monkeypatch, bus, node_loop)
    assert result.exit_code == 75
    assert json.loads(result.stdout.strip())["status"] == "no_terminal"
    assert len(bus.commands) == 2


def test_cli_does_not_retry_a_comment(
    monkeypatch: pytest.MonkeyPatch, node_loop: asyncio.AbstractEventLoop
) -> None:
    class SlowComment(Verifier):
        def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
            time.sleep(SLOW_S)
            return super().handle(request)

    bus = bus_over(SlowComment(0))
    result = invoke(monkeypatch, bus, node_loop, ["comment", "OMN-1", "--body", "x"])
    assert result.exit_code == 75
    assert len(bus.commands) == 1


@pytest.mark.parametrize(
    ("seconds", "refuses", "sends", "raised"),
    [
        (SLOW_S, False, 2, None),
        (STUCK_S, False, 2, "no_terminal"),
        (0.0, True, 1, "done_write_refused"),
    ],
    ids=["slow-passing", "stuck", "failing-proof"],
)
def test_closer_done_write(
    monkeypatch: pytest.MonkeyPatch,
    node_loop: asyncio.AbstractEventLoop,
    tmp_path: Path,
    seconds: float,
    refuses: bool,
    sends: int,
    raised: str | None,
) -> None:
    """The sprint closer's real Done write and bus call, over the same node."""
    bus = bus_over(Verifier(seconds, refuses=refuses))
    monkeypatch.setattr(lane_bus, "open_lab_run_bus", remote_over(bus, node_loop))
    closer = LinearTicketNode(
        BusTicketCall(
            bus_lane="fixture",
            timeout_seconds=WAIT_S,
            approval=approval_of("OMN-1"),
        ),
        tmp_path,
    )
    expected = (
        pytest.raises(RuntimeError, match=raised)
        if raised
        else contextlib.nullcontext()
    )
    with expected:
        closer.set_done(
            "OMN-1",
            ModelExpectedTicket(
                issue_id="uuid-1",
                state_id="st-review",
                assignee_id=None,
                updated_at="2026-12-01T00:00:00.000Z",
            ),
        )
    assert [c.operation.value for c in bus.commands].count("transition") == sends
