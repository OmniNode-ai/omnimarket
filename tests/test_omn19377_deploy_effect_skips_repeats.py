# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The deploy effect answers a repeat of a correlation the agent already answered (OMN-19377).

WHAT WAS MEASURED ON THE .201 DEV LANE, 2026-09-23
    The deploy effect consumed 53,016 ``redeploy-deploy-publish`` copies of one gate
    decision (correlation ``2d3ccad1``) and put every one of them through a full
    deploy-agent round trip: two fresh subscriptions, one signed publish to
    ``onex.cmd.deploy.rebuild-requested.v1`` and a wait for the answer. The agent
    rejected 52,398 of them as ``duplicate``. The effect consumes serially, so the seven
    real dev-lane commands queued behind the copies waited 3h18m to 5h14m. Before the
    OMN-19242 AC1 fix each copy cost the full 600 s timeout; after it, a median 134 ms.

WHAT THIS PINS
    Once a correlation's rebuild command has reached the broker, the answer to a
    repeat is already known: the agent keeps a record of every command it ran or
    refused, refuses a repeat as ``duplicate``, and consumes a command still queued
    behind a running job when it gets to it. The effect answers the repeat itself,
    with no publish and no subscription. ``busy`` is the one answer that keeps no
    record at the agent, so it releases the correlation. The record outlives the
    process; tests/test_omn19377_deploy_effect_durable_publish_record.py pins that.
"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.events.runtime_deployment import (
    EnumDeployRejectionReason,
    EnumRuntimeLane,
)
from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_ROOTS_ENV,
    resolved_overlay_roots,
)
from omnimarket.nodes.node_redeploy_deploy_effect.handlers.handler_deploy_publish_monitor import (
    TOPIC_REBUILD_COMPLETED,
    TOPIC_REBUILD_REJECTED,
    TOPIC_REBUILD_REQUESTED,
    HandlerDeployPublishMonitor,
)
from omnimarket.nodes.node_redeploy_deploy_effect.models.model_deploy_publish_command import (
    ModelDeployPublishCommand,
)
from omnimarket.nodes.node_redeploy_orchestrator.handlers.handler_redeploy_orchestrator import (
    TOPIC_DEPLOY_PUBLISH,
)
from omnimarket.testing.publisher_contract_fixture import publisher_event_type

# The timeout the effect ran with on the lane. A repeat that returns quickly only
# because the timeout is short would prove nothing.
_PRODUCTION_TIMEOUT_S = 600.0

_LIVE_CORRELATION = "2d3ccad1-6d0d-4f61-9f1d-5c5a8bd12d90"


@pytest.fixture(autouse=True)
def _no_installed_roll_window_gate_overlay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Run with no overlay root, so a host's live roll window gate cannot hold the command.

    A host that installs the dev roll window gate overlay in live mode hands every dev
    command to the gate, and these tests, which count the commands the effect publishes,
    then read zero (the lab host that runs the Done gate is such a host). The resolver
    also searches the registry root and the home directory, so those are emptied too.
    """
    monkeypatch.setenv(OVERLAY_ROOTS_ENV, str(tmp_path / "no-overlay-root"))
    monkeypatch.delenv("OMNIBASE_PATH", raising=False)
    monkeypatch.delenv("OMNI_HOME", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))


@pytest.mark.unit
def test_hermetic_no_overlay_root_outside_the_test_directory(tmp_path: Path) -> None:
    """The repeat skip tests resolve no overlay root from the host (OMN-26906)."""
    for root in resolved_overlay_roots():
        assert Path(root).is_relative_to(tmp_path), (
            f"the overlay resolver searches {root}, which a host install can fill"
        )


class _CountingBus(EventBusInmemory):
    """The in-memory bus, counting rebuild commands and monitor subscriptions."""

    def __init__(self, *, fail_first_command_publish: bool = False) -> None:
        super().__init__(environment="test", group="omn19377")
        self.commands: list[str] = []
        self.monitor_subscriptions = 0
        # Every publish and subscribe the bus served, whatever the topic. A repeat
        # that is skipped touches the bus not at all, which is the property the
        # backlog tests pin without reading a clock (OMN-19377 flaky bound).
        self.operations = 0
        self._fail_next_command_publish = fail_first_command_publish

    async def publish(self, topic: str, key: Any, value: Any, **kwargs: Any) -> Any:
        self.operations += 1
        if topic == TOPIC_REBUILD_REQUESTED:
            if self._fail_next_command_publish:
                self._fail_next_command_publish = False
                raise ConnectionError("broker unavailable")
            self.commands.append(json.loads(value)["correlation_id"])
        return await super().publish(topic, key, value, **kwargs)

    async def subscribe(self, topic: str, **kwargs: Any) -> Any:
        self.operations += 1
        if topic in (TOPIC_REBUILD_COMPLETED, TOPIC_REBUILD_REJECTED):
            self.monitor_subscriptions += 1
        return await super().subscribe(topic, **kwargs)


async def _deploy_agent(
    bus: EventBusInmemory,
    *,
    first_answer: EnumDeployRejectionReason | None = None,
    delay_s: float = 0.01,
    silent: bool = False,
) -> None:
    """Stand in for the deploy agent's dedupe.

    The first time a correlation arrives it is completed, or refused with
    ``first_answer``. Every later arrival of it is refused as ``duplicate``, which is
    what ``JobStore.is_duplicate`` answers on the lane. ``silent`` never answers, the
    shape of a command queued behind a running job.
    """
    seen: set[str] = set()

    async def _answer(correlation_id: str, repeat: bool) -> None:
        await asyncio.sleep(delay_s)
        if repeat or first_answer is not None:
            reason = EnumDeployRejectionReason.DUPLICATE if repeat else first_answer
            assert reason is not None
            await bus.publish(
                TOPIC_REBUILD_REJECTED,
                key=correlation_id.encode(),
                value=json.dumps(
                    {
                        "correlation_id": correlation_id,
                        "reason": reason.value,
                        "scope": "full",
                    }
                ).encode(),
            )
            return
        await bus.publish(
            TOPIC_REBUILD_COMPLETED,
            key=correlation_id.encode(),
            value=json.dumps(
                {"correlation_id": correlation_id, "status": "success"}
            ).encode(),
        )

    async def _on_command(message: object) -> None:
        correlation_id = json.loads(message.value)["correlation_id"]  # type: ignore[attr-defined]
        repeat = correlation_id in seen
        seen.add(correlation_id)
        if silent:
            return
        asyncio.get_running_loop().create_task(_answer(correlation_id, repeat))

    await bus.subscribe(
        TOPIC_REBUILD_REQUESTED, on_message=_on_command, group_id="fake-deploy-agent"
    )


class _DurableArms:
    """The effect's two durable arms, subscribed to the agent's topics as the runtime does.

    Each message goes to a FRESH handler instance, because the runtime builds one per
    routing entry and the command arm's instance is long gone by the time an answer
    arrives. ``outputs`` collects what each arm returned, in arrival order.
    """

    def __init__(self, bus: Any) -> None:
        self._bus = bus
        self.outputs: list[Any] = []

    async def start(self) -> _DurableArms:
        for topic in (TOPIC_REBUILD_COMPLETED, TOPIC_REBUILD_REJECTED):
            await self._bus.subscribe(
                topic, on_message=self._dispatcher(topic), group_id=f"arm-{topic}"
            )
        return self

    def _dispatcher(self, topic: str) -> Any:
        async def _dispatch(message: Any) -> None:
            envelope = ModelEventEnvelope[object](
                payload=json.loads(message.value), event_type=topic
            )
            handler = HandlerDeployPublishMonitor(event_bus=self._bus)
            self.outputs.append(await handler.handle(envelope))

        return _dispatch

    async def wait_for(self, count: int, *, timeout_s: float = 2.0) -> list[Any]:
        """Wait until the arms have handled ``count`` answers, failing loud if not."""
        deadline = time.monotonic() + timeout_s
        while len(self.outputs) < count:
            if time.monotonic() > deadline:
                pytest.fail(
                    f"the durable arms handled {len(self.outputs)} answers in "
                    f"{timeout_s}s, expected {count}"
                )
            await asyncio.sleep(0.01)
        return self.outputs


def _envelope(correlation_id: str) -> ModelEventEnvelope[Any]:
    command = ModelDeployPublishCommand(
        correlation_id=UUID(correlation_id), runtime_lane=EnumRuntimeLane.DEV
    )
    return ModelEventEnvelope(
        payload=command,
        correlation_id=command.correlation_id,
        event_type=publisher_event_type(TOPIC_DEPLOY_PUBLISH),
    )


@pytest.mark.unit
async def test_ac1_a_repeat_of_an_answered_correlation_is_not_published() -> None:
    """The live sequence: the deploy completes, then a copy of its command arrives."""
    bus = _CountingBus()
    await bus.start()
    try:
        await _deploy_agent(bus)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        await handler.handle(_envelope(_LIVE_CORRELATION))
        subscriptions_after_first = bus.monitor_subscriptions
        operations_after_first = bus.operations

        await handler.handle(_envelope(_LIVE_CORRELATION))
    finally:
        await bus.close()

    assert bus.commands == [_LIVE_CORRELATION], (
        f"the repeat reached the agent again: {len(bus.commands)} rebuild commands"
    )
    assert bus.monitor_subscriptions == subscriptions_after_first
    # The repeat returns without waiting because it never reaches the bus: no publish,
    # no subscription, so there is no answer to wait for. Counted, not timed.
    assert bus.operations == operations_after_first, (
        f"the repeat used the bus {bus.operations - operations_after_first} times"
    )


@pytest.mark.unit
async def test_ac1_a_duplicate_answer_is_remembered_too() -> None:
    """After a restart the first copy reaches the agent, which says ``duplicate``.

    That answer settles the correlation as surely as a completion does, so the
    copies behind it are not sent.
    """
    bus = _CountingBus()
    await bus.start()
    try:
        await _deploy_agent(bus, first_answer=EnumDeployRejectionReason.DUPLICATE)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        for _ in range(5):
            await handler.handle(_envelope(_LIVE_CORRELATION))
    finally:
        await bus.close()

    assert bus.commands == [_LIVE_CORRELATION]


@pytest.mark.unit
async def test_ac2_a_backlog_of_repeats_does_not_hold_the_next_command() -> None:
    """1000 copies of one decision, then a real command: the real one goes out now."""
    bus = _CountingBus()
    await bus.start()
    try:
        await _deploy_agent(bus)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        await handler.handle(_envelope(_LIVE_CORRELATION))

        real = str(uuid4())
        operations_before_backlog = bus.operations
        for _ in range(1000):
            await handler.handle(_envelope(_LIVE_CORRELATION))
        operations_after_backlog = bus.operations
        commands_after_backlog = list(bus.commands)
        await handler.handle(_envelope(real))
    finally:
        await bus.close()

    # Ordering and counts, no clock: the 1000 repeats cost the broker nothing, so
    # the real command is the very next thing the bus serves and goes out at once.
    assert commands_after_backlog == [_LIVE_CORRELATION], (
        "the repeats produced a rebuild command"
    )
    assert operations_after_backlog == operations_before_backlog, (
        f"the backlog used the bus {operations_after_backlog - operations_before_backlog} "
        "times; each use is a broker round trip the real command waits behind"
    )
    assert bus.commands == [_LIVE_CORRELATION, real]


@pytest.mark.unit
async def test_ac3_a_skipped_repeat_is_its_own_outcome() -> None:
    """Not a rejection by the agent, not a timeout, not a rollback, and no event."""
    bus = _CountingBus()
    await bus.start()
    try:
        await _deploy_agent(bus)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        first = await handler.handle(_envelope(_LIVE_CORRELATION))
        repeat = await handler.handle(_envelope(_LIVE_CORRELATION))
    finally:
        await bus.close()

    assert first.metrics["duplicate_skipped"] == 0.0
    assert first.metrics["rebuild_published"] == 1.0
    assert repeat.events == ()
    assert repeat.metrics["duplicate_skipped"] == 1.0
    assert repeat.metrics["rebuild_rejected"] == 0.0
    assert repeat.metrics["timed_out"] == 0.0
    assert repeat.metrics["rolled_back"] == 0.0
    assert repeat.metrics["rebuild_success"] == 0.0


@pytest.mark.unit
async def test_ac4_a_command_whose_publish_raised_is_published_on_redelivery() -> None:
    """A publish that never reached the broker must not read as an answered command."""
    bus = _CountingBus(fail_first_command_publish=True)
    await bus.start()
    try:
        await _deploy_agent(bus)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        with pytest.raises(ConnectionError):
            await handler.handle(_envelope(_LIVE_CORRELATION))
        await handler.handle(_envelope(_LIVE_CORRELATION))
    finally:
        await bus.close()

    assert bus.commands == [_LIVE_CORRELATION]


@pytest.mark.unit
async def test_a_busy_refusal_is_not_remembered() -> None:
    """``busy`` is the one answer the agent keeps no record of.

    It commits past the command without a job, so a re-publish of the same
    correlation is the only way that deploy ever runs. Skipping it would drop a real
    deploy silently. The command arm does not wait for the answer (OMN-18143), so
    the busy reaches the effect through its durable rejection arm.
    """
    bus = _CountingBus()
    await bus.start()
    try:
        arms = await _DurableArms(bus).start()
        await _deploy_agent(bus, first_answer=EnumDeployRejectionReason.BUSY)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        await handler.handle(_envelope(_LIVE_CORRELATION))
        await arms.wait_for(1)
        await handler.handle(_envelope(_LIVE_CORRELATION))
    finally:
        await bus.close()

    assert bus.commands == [_LIVE_CORRELATION, _LIVE_CORRELATION]


@pytest.mark.unit
async def test_a_command_with_no_answer_is_not_published_again() -> None:
    """A timeout does not call for a second publish.

    The command is on the broker and the agent consumes it when it gets to it; a
    second publish only lands behind it and is refused as ``duplicate``. On the dev
    lane from 2026-09-24T19:00Z to 2026-09-25T06:37Z the agent refused 72 records of
    ``onex.cmd.deploy.rebuild-requested.v1`` (49 duplicate, 23 superseded) and none
    as ``busy``; the re-publishes after an unanswered wait were all among them.
    """
    bus = _CountingBus()
    await bus.start()
    try:
        await _deploy_agent(bus, silent=True)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        await handler.handle(_envelope(_LIVE_CORRELATION))
        repeat = await handler.handle(_envelope(_LIVE_CORRELATION))
    finally:
        await bus.close()

    assert bus.commands == [_LIVE_CORRELATION]
    assert repeat.metrics["duplicate_skipped"] == 1.0


@pytest.mark.unit
async def test_a_different_correlation_still_deploys() -> None:
    """The memory is per correlation, not a latch that swallows the next deploy."""
    bus = _CountingBus()
    await bus.start()
    try:
        await _deploy_agent(bus)
        handler = HandlerDeployPublishMonitor(event_bus=bus)
        other = str(uuid4())
        await handler.handle(_envelope(_LIVE_CORRELATION))
        await handler.handle(_envelope(other))
    finally:
        await bus.close()

    assert bus.commands == [_LIVE_CORRELATION, other]
