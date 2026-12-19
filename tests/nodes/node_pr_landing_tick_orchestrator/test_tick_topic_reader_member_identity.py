# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Back-to-back tick passes both join the consumer group (OMN-27937).

The Kafka bus derives a static ``group.instance.id`` from the group and the pod hostname, and a
static member does not leave the group when its consumer stops. Each CronJob pass runs in a new pod,
so the next pass joined under a different identity while the previous member still held its place,
and the join waited past ``join_timeout_s``: every other pass ended with TickJoinTimeoutError
(recorded for the landing namespace CronJob, passes 02:27Z to 02:30Z, one joined and one timed out).
The reader pins one member identity per consumer group, so a new pod replaces the previous member.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable

import pytest
from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_topic_reader import (
    BusTickTopicReader,
    TickJoinTimeoutError,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.models.model_tick_overlay import (
    ModelTickTopicSelection,
)

pytestmark = pytest.mark.unit

TOPIC = "onex.evt.omnimarket.pr-landing-tick-facts-recorded.v1"
GROUP = "landing-tick-orchestrator-cutover-lab-k8s"
# A static member's session outlives the pod that held it by this many later passes.
LINGER_PASSES = 1


class _Config(BaseModel):
    model_config = ConfigDict(frozen=True)
    group_instance_id: str | None = None


class _Handle:
    async def stop(self) -> None:
        # A static member stays registered: stopping the consumer sends no LeaveGroup.
        return None


class _Broker:
    """Group state: static members by instance id, each expiring after LINGER_PASSES later passes."""

    def __init__(self) -> None:
        self.pass_number = 0
        self.members: dict[str, int] = {}

    def begin_pass(self) -> int:
        self.pass_number += 1
        self.members = {
            member: joined
            for member, joined in self.members.items()
            if self.pass_number - joined <= LINGER_PASSES
        }
        return self.pass_number


class _Bus:
    def __init__(self, broker: _Broker, hostname: str) -> None:
        self._broker = broker
        self._hostname = hostname
        self._config = _Config()

    @property
    def config(self) -> _Config:
        return self._config

    async def subscribe(
        self,
        topic: str,
        on_message: Callable[[object], Awaitable[None]] | None = None,
        *,
        group_id: str | None = None,
        auto_offset_reset: str | None = None,
    ) -> _Handle:
        instance = self._config.group_instance_id or f"{group_id}.{self._hostname}"
        others = [m for m in self._broker.members if m != instance]
        if others:
            # The group rebalance waits for the lingering member that has a different identity.
            await asyncio.sleep(3600)
        self._broker.members[instance] = self._broker.pass_number
        return _Handle()


class _Opener:
    def __init__(self, broker: _Broker) -> None:
        self._broker = broker
        self._bus: _Bus | None = None

    def next_pod(self) -> int:
        number = self._broker.begin_pass()
        self._bus = _Bus(self._broker, f"tick-orchestrator-pod-{number}")
        return number

    def __call__(self, **kwargs: object) -> _Opener:
        return self

    async def __aenter__(self) -> _Bus:
        assert self._bus is not None
        return self._bus

    async def __aexit__(self, *exc: object) -> None:
        return None


def _selection() -> ModelTickTopicSelection:
    return ModelTickTopicSelection(
        join_timeout_s=0.2,
        topic=TOPIC,
        consumer_group=GROUP,
        bus_lane="dev",
        workspace_root="/ws",
    )


def _install(monkeypatch: pytest.MonkeyPatch) -> _Opener:
    opener = _Opener(_Broker())
    monkeypatch.setattr(
        "omnimarket.handlers.overlay_store.bus_opener.open_lane_bus", opener
    )
    return opener


def test_tick_topic_reader_back_to_back_passes_join(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = _install(monkeypatch)
    for _ in range(2):
        opener.next_pod()
        assert BusTickTopicReader(_selection()).read(5, 0.05) == []


def test_recorded_tick_join_every_other_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    opener = _install(monkeypatch)
    outcomes: list[str] = []
    for _ in range(6):
        opener.next_pod()
        try:
            BusTickTopicReader(_selection()).read(5, 0.05)
            outcomes.append("joined")
        except TickJoinTimeoutError:
            outcomes.append("timeout")
    assert outcomes == ["joined"] * 6
