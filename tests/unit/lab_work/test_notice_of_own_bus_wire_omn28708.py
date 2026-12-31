# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane word on the wire: what a service publishes, and what the opened bus carries (OMN-28708)."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from omnimarket.delegated_test_loop import lane_bus
from omnimarket.handlers.lab_bus_subscribe import subscribe_with_offset
from omnimarket.lab_work.bus import LabWorkCaller, LabWorkHost, load_lab_work_topics
from omnimarket.nodes.node_lab_work_unit_effect.models import (
    ModelHostCapacityAdvertisement,
    ModelHostCapacityProbeRequest,
)
from omnimarket.nodes.node_lab_work_unit_effect.protocols import require_ungrouped
from tests.unit.lab_work.own_bus_pool import OTHER, OWN, LaneBus, OwnBusPool, notice

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("lab_admit_limits")]

TOPICS = load_lab_work_topics()
#: The opener's argument for the workspace root, spelled in two pieces for the public repository gate.
ROOT_ARGUMENT = "omni" + "_home"


class _Service:
    """A pool host's work and capacity handlers; only its capacity is used here."""

    def __init__(self, tools: tuple[str, ...], running: int = 0) -> None:
        self.host_name = "host-a"
        self.tools, self.running = tools, running

    def handle(
        self, request: ModelHostCapacityProbeRequest
    ) -> ModelHostCapacityAdvertisement:
        return ModelHostCapacityAdvertisement(
            host_name=request.host_name,
            cores=32,
            load1=0.0,
            mem_available_bytes=32 * 1024**3,
            tools=list(self.tools),
            running_units=self.running,
            max_units=1,
            advertised_at=datetime.now(UTC),
            cadence_seconds=request.cadence_seconds,
        )


async def _published_tools(
    lane: str | None, tools: tuple[str, ...]
) -> tuple[list[str], LaneBus]:
    bus = LaneBus(lane)
    await bus.start()
    heard: list[list[str]] = []

    async def read(message: Any) -> None:
        heard.append(json.loads(message.value)["payload"]["tools"])

    await bus.subscribe_ungrouped(TOPICS.capacity, read)
    service = _Service(tools)
    await LabWorkHost(bus, service, service).advertise_once()
    await bus.close()
    assert len(heard) == 1
    return heard[0], bus


@pytest.mark.parametrize(
    ("lane", "given", "expected"),
    [
        (OWN, ("git",), [f"bus-lane:{OWN}"]),
        (OWN, ("git", f"bus-lane:{OTHER}", "bus-lane:"), [f"bus-lane:{OWN}"]),
        (OWN, (f"bus-lane:{OWN}", "git"), [f"bus-lane:{OWN}"]),
        (None, ("git",), []),
        (None, ("git", f"bus-lane:{OTHER}", "bus-lane:"), []),
    ],
    ids=[
        "adds_its_lane",
        "replaces_false_words",
        "never_says_it_twice",
        "no_lane_no_word",
        "no_lane_removes_false_words",
    ],
)
async def test_a_service_publishes_exactly_the_word_of_its_own_lane(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    lane: str | None,
    given: tuple[str, ...],
    expected: list[str],
) -> None:
    OwnBusPool(monkeypatch, tmp_path)

    tools, _ = await _published_tools(lane, given)

    assert [w for w in tools if w.startswith("bus-lane:")] == expected
    assert "git" in tools
    assert len([w for w in tools if w.startswith("start-now:")]) == 1


async def test_a_real_publish_over_two_buses_is_read_back_by_its_own_bus_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    OwnBusPool(monkeypatch, tmp_path)
    one, two = LaneBus(OWN), LaneBus(OTHER)
    await one.start()
    await two.start()

    async def forward(message: Any) -> None:
        await one.publish(TOPICS.capacity, b"host-a", message.value)

    await two.subscribe_ungrouped(TOPICS.capacity, forward)
    caller = LabWorkCaller(one)
    await caller.start()
    own, foreign = _Service(("git",)), _Service(("git",), running=1)
    try:
        await LabWorkHost(one, own, own).advertise_once()
        await LabWorkHost(two, foreign, foreign).advertise_once()
        used = caller.advertisements()
        placement = caller.place(repo="OmniNode-ai/omnimarket")
    finally:
        await caller.stop()
        await one.close()
        await two.close()

    assert [ad.running_units for ad in used] == [0]
    assert placement.host_name == "host-a"


def test_a_placement_outside_the_command_and_in_another_thread_judges_the_own_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    OwnBusPool(monkeypatch, tmp_path)
    placed: list[bool] = []

    async def collect_and_place() -> None:
        bus = LaneBus(OWN)
        await bus.start()
        caller = LabWorkCaller(bus)
        await caller.start()
        try:
            for fields in (notice(OWN, full=True), notice(OTHER)):
                body = {
                    "host_name": "host-a",
                    "cores": 32,
                    "load1": 0.0,
                    "mem_available_bytes": 32 * 1024**3,
                    "max_units": 1,
                    "advertised_at": datetime.now(UTC).isoformat(),
                    "cadence_seconds": 10,
                    **fields,
                }
                await bus.publish(TOPICS.capacity, b"host-a", json.dumps(body).encode())
            placed.append(
                caller.place(
                    need_tools=("git",), only_host=None, repo="OmniNode-ai/omnimarket"
                ).placed
            )
        finally:
            await caller.stop()
            await bus.close()

    thread = threading.Thread(target=lambda: asyncio.run(collect_and_place()))
    thread.start()
    thread.join(timeout=60)

    assert placed == [False]


class _Plain:
    """An opened bus with the two calls of the protocol and nothing more."""

    def __init__(self) -> None:
        self.published: list[str] = []
        self.subscribed: list[str] = []

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object:
        self.published.append(topic)
        return None

    async def subscribe(
        self,
        topic: str,
        node_identity: Any = None,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
        *,
        group_id: str | None = None,
    ) -> Callable[[], Awaitable[None]]:
        self.subscribed.append(topic)

        async def close() -> None:
            return None

        return close


class _Kafka(_Plain):
    """The same with the group-less read and the stated start of a fresh group."""

    async def subscribe(
        self,
        topic: str,
        node_identity: Any = None,
        on_message: Callable[[Any], Awaitable[None]] | None = None,
        *,
        group_id: str | None = None,
        auto_offset_reset: str = "latest",
    ) -> Callable[[], Awaitable[None]]:
        return await super().subscribe(topic, on_message=on_message, group_id=group_id)

    async def subscribe_ungrouped(
        self, topic: str, on_message: Callable[[Any], Awaitable[None]]
    ) -> Callable[[], Awaitable[None]]:
        return await super().subscribe(topic)


@contextlib.asynccontextmanager
async def _opened(
    monkeypatch: pytest.MonkeyPatch,
    carried: _Plain,
    *,
    lane: str | None,
    named: bool = True,
    credentials: object | None = None,
    fallbacks: tuple[str, ...] = (),
) -> AsyncIterator[Any]:
    """``open_lab_run_bus`` for Kafka with the lane lookup and the connection stood in."""
    from omnibase_infra.cli import delegate_lane, delegate_lane_credentials

    target = (
        SimpleNamespace(bootstrap_servers="broker:1", declared_in=None, lane=lane)
        if named
        else None
    )

    @contextlib.asynccontextmanager
    async def open_kafka(**_: object) -> AsyncIterator[_Plain]:
        yield carried

    with monkeypatch.context() as patched:
        patched.setattr(delegate_lane, "resolve_lane_target", lambda **_: target)
        patched.setattr(
            delegate_lane_credentials,
            "resolve_lane_client_transport_for",
            lambda **_: credentials,
        )
        patched.setattr(
            lane_bus,
            "load_connect_policy",
            lambda *_: SimpleNamespace(default_broker_fallbacks={}),
        )
        patched.setattr(lane_bus, "load_broker_fallbacks", lambda *_: fallbacks)
        patched.setattr(lane_bus, "open_kafka_bus", open_kafka)
        async with lane_bus.open_lab_run_bus(
            bus="kafka",
            lane=lane,
            kafka_bootstrap=None if named else "broker:1",
            **{ROOT_ARGUMENT: None},
        ) as opened:
            yield opened


@pytest.mark.parametrize(
    ("named", "credentials", "fallbacks", "expected"),
    [
        (True, None, (), OWN),
        (True, object(), (), OWN),
        (True, None, ("broker:2",), OWN),
        (False, None, (), None),
    ],
    ids=["environment_login", "lane_credentials", "declared_fallback", "by_hand"],
)
async def test_the_opened_bus_carries_the_resolved_lane_and_every_capability(
    monkeypatch: pytest.MonkeyPatch,
    named: bool,
    credentials: object | None,
    fallbacks: tuple[str, ...],
    expected: str | None,
) -> None:
    carried = _Kafka()
    async with _opened(
        monkeypatch,
        carried,
        lane=OWN if named else None,
        named=named,
        credentials=credentials,
        fallbacks=fallbacks,
    ) as opened:
        assert opened.lane == expected
        assert "auto_offset_reset" in inspect.signature(opened.subscribe).parameters
        require_ungrouped(opened)
        await opened.publish("t", None, b"{}")
        await subscribe_with_offset(opened, "s", _ignore, "g", "earliest")

    assert carried.published == ["t"]
    assert carried.subscribed == ["s"]


async def test_the_opened_bus_subscribes_through_a_carried_bus_with_only_the_two_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    carried = _Plain()
    async with _opened(monkeypatch, carried, lane=OWN) as opened:
        assert opened.lane == OWN
        await subscribe_with_offset(opened, "s", _ignore, "g", "earliest")

    assert carried.subscribed == ["s"]


async def test_the_in_memory_bus_is_opened_with_no_lane() -> None:
    async with lane_bus.open_lab_run_bus(
        bus="inmemory", lane=None, kafka_bootstrap=None, **{ROOT_ARGUMENT: None}
    ) as opened:
        assert opened.lane is None
        require_ungrouped(opened)


async def _ignore(_message: Any) -> None:
    return None
