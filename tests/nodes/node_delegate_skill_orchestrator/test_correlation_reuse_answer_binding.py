# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A command that reuses an earlier command's correlation gets its own answer.

Correlation is the retry identity and callers reuse it. The runtime waiter hears
any terminal on the correlation, so an earlier command's completion delivered
first used to answer a later command with different content: the second caller
received the first answer as success, stamped with its own command id.

The claim store now binds the operation and input identity of each command, so a
different command on a reused correlation is refused with a typed failure, while
a true replay of the same operation and input still runs and answers.

The components are the real handler, the real claim store over SQLite and the
real runtime dispatch port; only the bus transport is synthetic.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.delegation.wire.model_delegation_completed import (
    ModelDelegationCompleted,
)
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.runtime.dispatch_envelope_context import bind_dispatch_envelope

from omnimarket.models.delegation.wire.model_delegate_skill_request import (
    ModelDelegateSkillRequest,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.handlers.handler_delegate_skill import (
    HandlerDelegateSkill,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
    DelegationClaimPort,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_runtime_delegation_dispatch import (
    RuntimeDelegationDispatchPort,
    load_runtime_delegation_dispatch_config,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.protocol_delegation_event_bus import (
    ProtocolDelegationEventBus,
)
from omnimarket.projection.sqlite_database import SqliteDatabaseAdapter

pytestmark = pytest.mark.unit

_FIRST = "first operation"
_SECOND = "second operation, different content"
_Callback = Callable[[object], Awaitable[None]]


class _RuntimeKilled(BaseException):
    """A process loss cannot execute the graceful CancelledError branch."""


class _Message:
    def __init__(self, value: bytes) -> None:
        self.value = value


class _SyntheticBus:
    """Delivers each command's scripted completions, earlier answers included."""

    def __init__(self, completed_topic: str, command_topic: str) -> None:
        self._completed_topic = completed_topic
        self._command_topic = command_topic
        self._subscribers: dict[str, list[_Callback]] = {}
        self.command_seen = asyncio.Event()
        # Content each command's prompt is answered with, in delivery order.
        self.script: dict[str, list[str]] = {}

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: object = None
    ) -> None:
        if topic != self._command_topic:
            return
        command = json.loads(value)["payload"]
        self.command_seen.set()
        correlation_id = UUID(command["correlation_id"])
        for content in self.script.get(command["prompt"].split("\n")[0], []):
            await self._deliver_completion(correlation_id, content)

    async def _deliver_completion(self, correlation_id: UUID, content: str) -> None:
        terminal = ModelDelegationCompleted(
            correlation_id=correlation_id,
            task_type="document",
            model_used="synthetic-model",
            endpoint_url="http://synthetic.invalid/v1",
            content=content,
            quality_passed=True,
            quality_score=0.95,
            latency_ms=5,
            fallback_to_claude=False,
            attempts_count=1,
        )
        body = json.dumps(
            {
                "payload": terminal.model_dump(mode="json"),
                "event_type": "omnibase-infra.delegation-completed",
            }
        ).encode()
        for callback in self._subscribers.get(self._completed_topic, []):
            await callback(_Message(body))

    async def subscribe(
        self,
        topic: str,
        node_identity: object | None = None,
        on_message: _Callback | None = None,
        **kwargs: object,
    ) -> Callable[[], Awaitable[None]]:
        assert on_message is not None
        self._subscribers.setdefault(topic, []).append(on_message)

        async def unsubscribe() -> None:
            self._subscribers[topic].remove(on_message)

        return unsubscribe


class _KillAfterPublish:
    """Runs the real port until the inner intent is published, then loses the process."""

    def __init__(self, inner: RuntimeDelegationDispatchPort, bus: _SyntheticBus):
        self._inner = inner
        self._bus = bus

    async def dispatch(self, **kwargs: Any) -> dict[str, object]:
        task = asyncio.create_task(self._inner.dispatch(**kwargs))
        await asyncio.wait_for(self._bus.command_seen.wait(), timeout=5)
        task.cancel()
        raise _RuntimeKilled


def _request(correlation_id: UUID, prompt: str) -> ModelDelegateSkillRequest:
    return ModelDelegateSkillRequest(
        prompt=prompt,
        task_type="document",
        source="codex",
        correlation_id=correlation_id,
        tenant_id="test-tenant",
        session_id=str(uuid4()),
        metadata={"ticket_id": "OMN-27774", "caller_lane": "correlation-reuse-test"},
    )


async def _handle(
    handler: HandlerDelegateSkill,
    request: ModelDelegateSkillRequest,
    delivery_id: UUID,
) -> ModelDelegateSkillCompleted | ModelDelegateSkillFailed | None:
    with bind_dispatch_envelope(
        ModelEventEnvelope[object](
            envelope_id=delivery_id,
            payload={},
            correlation_id=request.correlation_id,
            envelope_timestamp=datetime.now(UTC),
        )
    ):
        return await asyncio.wait_for(handler.handle(request), timeout=10)


class _Rig:
    def __init__(self, tmp_path: Path) -> None:
        config = load_runtime_delegation_dispatch_config().model_copy(
            update={"wait_timeout_seconds": 3}
        )
        self.bus = _SyntheticBus(config.topics.completed, config.topics.command)
        self.port = DelegationClaimPort(
            database=SqliteDatabaseAdapter(tmp_path / "claims.sqlite")
        )
        self.dispatch = RuntimeDelegationDispatchPort(
            event_bus=cast(ProtocolDelegationEventBus, self.bus),
            config=config,
        )
        self.handler = HandlerDelegateSkill(
            dispatch_port=self.dispatch, idempotency_port=self.port
        )

    async def interrupted_first_command(self, correlation_id: UUID) -> None:
        """The earlier command publishes its inner intent, then its outer process is lost."""
        killed = HandlerDelegateSkill(
            dispatch_port=_KillAfterPublish(self.dispatch, self.bus),
            idempotency_port=self.port,
        )
        with pytest.raises(_RuntimeKilled):
            await _handle(killed, _request(correlation_id, _FIRST), uuid4())
        self.bus.command_seen.clear()


@pytest.fixture
def rig(tmp_path: Path) -> _Rig:
    return _Rig(tmp_path)


def _content(terminal: object) -> str | None:
    if isinstance(terminal, ModelDelegateSkillCompleted):
        return terminal.response
    return None


async def test_correlation_reuse_does_not_answer_with_the_earlier_command(
    rig: _Rig,
) -> None:
    correlation_id = uuid4()
    await rig.interrupted_first_command(correlation_id)
    # The earlier completion lands first, then the second command's own.
    rig.bus.script[_SECOND] = ["ANSWER-FIRST", "ANSWER-SECOND"]

    second_delivery = uuid4()
    terminal = await _handle(
        rig.handler, _request(correlation_id, _SECOND), second_delivery
    )

    assert terminal is not None
    assert _content(terminal) != "ANSWER-FIRST"
    # Its own answer or a typed failure, stamped with its own command id.
    assert _content(terminal) == "ANSWER-SECOND" or isinstance(
        terminal, ModelDelegateSkillFailed
    )
    assert terminal.command_id == second_delivery


async def test_replay_binds_operation_and_input_identity(rig: _Rig) -> None:
    correlation_id = uuid4()
    rig.bus.script[_FIRST] = ["ANSWER-FIRST"]
    first = await _handle(rig.handler, _request(correlation_id, _FIRST), uuid4())
    assert _content(first) == "ANSWER-FIRST"

    # A true replay: same operation and input, a new delivery on the correlation.
    replay_delivery = uuid4()
    replay = await _handle(
        rig.handler, _request(correlation_id, _FIRST), replay_delivery
    )
    assert _content(replay) == "ANSWER-FIRST"
    assert replay is not None
    assert replay.command_id == replay_delivery

    # A different operation on the same correlation is refused, never served.
    other = await _handle(rig.handler, _request(correlation_id, _SECOND), uuid4())
    assert isinstance(other, ModelDelegateSkillFailed)
    assert "correlation_reused_by_different_command" in str(other.error_message)

    from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_delegation_claim import (
        request_input_identity,
    )

    identity = request_input_identity(_request(correlation_id, _FIRST))
    assert identity == request_input_identity(_request(uuid4(), _FIRST))
    assert identity != request_input_identity(_request(correlation_id, _SECOND))


async def test_new_correlation_correct_answer_after_an_earlier_command(
    rig: _Rig,
) -> None:
    await rig.interrupted_first_command(uuid4())
    rig.bus.script[_SECOND] = ["ANSWER-SECOND"]

    terminal = await _handle(rig.handler, _request(uuid4(), _SECOND), uuid4())

    assert _content(terminal) == "ANSWER-SECOND"


@pytest.mark.parametrize("same_correlation", [True, False])
async def test_replay_binds_operation_on_a_reused_delivery_id(
    rig: _Rig, same_correlation: bool
) -> None:
    correlation_id = uuid4()
    delivery_id = uuid4()
    rig.bus.script[_FIRST] = ["ANSWER-FIRST"]
    first = await _handle(rig.handler, _request(correlation_id, _FIRST), delivery_id)
    assert _content(first) == "ANSWER-FIRST"

    # A redelivery of the same record is still served the held answer.
    redelivery = await _handle(
        rig.handler, _request(correlation_id, _FIRST), delivery_id
    )
    assert _content(redelivery) == "ANSWER-FIRST"

    # The same delivery id carrying different content is refused, never served.
    rig.bus.command_seen.clear()
    other = await _handle(
        rig.handler,
        _request(correlation_id if same_correlation else uuid4(), _SECOND),
        delivery_id,
    )
    assert isinstance(other, ModelDelegateSkillFailed)
    assert "delivery_id_reused_by_different_command" in str(other.error_message)
    assert other.terminal_failure_cause is not None
    assert other.attempts_count == 0
    assert not rig.bus.command_seen.is_set()

    # The refusal does not take the first command's terminal slot.
    again = await _handle(rig.handler, _request(correlation_id, _FIRST), delivery_id)
    assert _content(again) == "ANSWER-FIRST"
