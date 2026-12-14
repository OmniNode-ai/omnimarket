# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_ask_done_check_schedule_compute: the runtime tick sends the standing ask done checks (OMN-27026).

The effect (node_ask_done_check_effect) subscribes to the request topic and had no producer; the schedule node is
now its producer. The contracts are read from disk and the schedule is booted through ``wire_from_manifest``, the
call the kernel makes, with an in-memory bus.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.auto_wiring.models import ModelAutoWiringManifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.models.model_ask_done_check_request import ModelAskDoneCheckRequest
from omnimarket.nodes.node_ask_done_check_effect.adapters import InMemoryFloorRead
from omnimarket.nodes.node_ask_done_check_effect.handlers import (
    HandlerAskDoneCheck,
    HandlerAskDoneCheckBus,
)
from omnimarket.nodes.node_ask_done_check_effect.models import (
    EnumCheckVerdict,
)
from omnimarket.nodes.node_ask_done_check_effect.models import (
    ModelAskDoneCheckRequest as EffectRequest,
)
from omnimarket.nodes.node_ask_done_check_effect.overlay import load_overlay
from omnimarket.nodes.node_ask_done_check_effect.protocols import ModelFloorRead
from omnimarket.nodes.node_ask_done_check_schedule_compute.handlers.handler_ask_done_check_schedule import (
    HandlerAskDoneCheckSchedule,
    schedule_config,
    standing_asks,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from omnimarket.validators.contract_topic_graph import GRAPH_PACKAGES, build_graph

pytestmark = pytest.mark.unit

NODES = Path(__file__).parents[3] / "src" / "omnimarket" / "nodes"
SCHEDULE_NODE = "node_ask_done_check_schedule_compute"
EFFECT_NODE = "node_ask_done_check_effect"
TICK_TOPIC = "onex.intent.platform.runtime-tick.v1"
REQUEST_TOPIC = "onex.cmd.omnimarket.ask-done-check-requested.v1"
DAY = dt.datetime(2026, 12, 8, tzinfo=dt.UTC)


def _contract(node: str) -> dict[str, Any]:
    loaded = yaml.safe_load((NODES / node / "contract.yaml").read_text())
    assert isinstance(loaded, dict)
    return loaded


def _tick(now: dt.datetime, interval_ms: int = 1000) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=now,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=now,
        correlation_id=uuid4(),
        scheduler_id="test-scheduler",
        tick_interval_ms=interval_ms,
    )


def test_the_interval_is_900_seconds() -> None:
    assert schedule_config().interval_seconds == 900


@pytest.mark.parametrize(
    ("offset_s", "fires"),
    [(0, True), (1, False), (450, False), (899, False), (900, True), (901, False)],
)
def test_only_the_tick_that_opens_a_window_sends_the_request(
    offset_s: float, fires: bool
) -> None:
    now = DAY + dt.timedelta(hours=7, seconds=offset_s)
    result = HandlerAskDoneCheckSchedule().handle(_tick(now))
    assert (result is not None) is fires


def test_the_request_carries_the_standing_asks_and_writes_no_row() -> None:
    result = HandlerAskDoneCheckSchedule().handle(_tick(DAY + dt.timedelta(hours=7)))
    assert isinstance(result, ModelAskDoneCheckRequest)
    assert result.write is False
    assert result.asks == standing_asks()
    assert len(result.asks) >= 1


def test_the_request_is_the_shape_the_effect_accepts() -> None:
    result = HandlerAskDoneCheckSchedule().handle(_tick(DAY + dt.timedelta(hours=7)))
    assert result is not None
    assert EffectRequest.model_validate_json(result.model_dump_json()) == result


def test_the_schedule_publishes_exactly_the_request_topic_the_effect_subscribes_to() -> (
    None
):
    schedule = _contract(SCHEDULE_NODE)
    effect = _contract(EFFECT_NODE)
    assert schedule["event_bus"]["subscribe_topics"] == [TICK_TOPIC]
    assert schedule["event_bus"]["publish_topics"] == [REQUEST_TOPIC]
    assert schedule["terminal_event"] == REQUEST_TOPIC
    assert effect["runtime_dispatch"]["command_topic"] == REQUEST_TOPIC
    assert effect["event_bus"]["subscribe_topics"] == [REQUEST_TOPIC]


def test_the_schedule_holds_the_broker_grants_its_topics_need() -> None:
    grants = {
        (g["name"], g["operation"])
        for block in _contract(SCHEDULE_NODE)["broker_acl_grants"]
        for g in block["grants"]
    }
    assert grants == {
        (TICK_TOPIC, "READ"),
        (TICK_TOPIC, "DESCRIBE"),
        (REQUEST_TOPIC, "WRITE"),
        (REQUEST_TOPIC, "DESCRIBE"),
    }


def test_the_request_topic_has_the_schedule_node_as_its_producer(
    tmp_path: Path,
) -> None:
    roots = {package: tmp_path / package for package in GRAPH_PACKAGES}
    for root in roots.values():
        root.mkdir(parents=True, exist_ok=True)
    roots["omnimarket"] = NODES.parent
    graph = build_graph(roots=roots)
    assert any(SCHEDULE_NODE in p for p in graph.producers.get(REQUEST_TOPIC, ()))
    assert any(EFFECT_NODE in c for c in graph.consumers.get(REQUEST_TOPIC, ()))


EXAMPLE = NODES / EFFECT_NODE / "overlay.example.yaml"


def test_the_scheduled_request_reads_the_check_lane_through_the_effect() -> None:
    """The scheduled request, handed to the effect's checking handler, reads the ledger and appends nothing."""
    request = HandlerAskDoneCheckSchedule().handle(_tick(DAY + dt.timedelta(hours=7)))
    assert request is not None
    overlay = load_overlay({"ONEX_ASK_DONE_CHECK_OVERLAY": str(EXAMPLE)})
    ledger = InMemoryLedger()
    result = HandlerAskDoneCheck(
        overlay,
        InMemoryFloorRead(ModelFloorRead(error="unused")),
        ledger,
        ledger,
        clock=lambda: DAY + dt.timedelta(hours=7),
    ).handle(request)
    assert [v.verdict for v in result.verdicts] == [EnumCheckVerdict.FALSE]
    assert [v.written for v in result.verdicts] == ["no"]
    assert ledger.append_requests == {}
    ledger.lines.append(
        "2026-12-08T06:00:00Z | STATUS | lane=ask-check | src=ask-check | verdict=TRUE | x"
    )
    again = HandlerAskDoneCheck(
        overlay,
        InMemoryFloorRead(ModelFloorRead(error="unused")),
        ledger,
        ledger,
        clock=lambda: DAY + dt.timedelta(hours=7),
    ).handle(request)
    assert [v.verdict for v in again.verdicts] == [EnumCheckVerdict.TRUE]


def test_the_scheduled_request_on_a_deployment_with_no_overlay_reads_unknown() -> None:
    request = HandlerAskDoneCheckSchedule().handle(_tick(DAY + dt.timedelta(hours=7)))
    assert request is not None
    result = HandlerAskDoneCheckBus(environ={}).handle(request)
    assert {v.verdict for v in result.verdicts} == {EnumCheckVerdict.UNKNOWN}
    assert {v.written for v in result.verdicts} == {"no"}
    assert result.terminal_failure_cause == "deployment-unreadable"


def _tick_wire(now: dt.datetime) -> bytes:
    tick = _tick(now)
    envelope: ModelEventEnvelope[object] = ModelEventEnvelope(
        payload=tick.model_dump(mode="json"),
        correlation_id=tick.correlation_id,
        envelope_timestamp=now,
    )
    return envelope.model_dump_json().encode("utf-8")


async def _drive(now: dt.datetime, *, wait_seconds: float) -> list[bytes]:
    manifest = discover_contracts_from_paths([NODES / SCHEDULE_NODE / "contract.yaml"])
    assert not manifest.errors, manifest.errors
    bus = EventBusInmemory(environment="ask-done-check", group="ask-done-check")
    await bus.start()
    seen: list[bytes] = []
    got = asyncio.Event()

    def _collector() -> Callable[[object], Awaitable[None]]:
        async def _collect(message: object) -> None:
            seen.append(bytes(getattr(message, "value", b"")))
            got.set()

        return _collect

    await bus.subscribe(REQUEST_TOPIC, on_message=_collector(), group_id="probe")
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        ModelAutoWiringManifest(contracts=tuple(manifest.contracts)),
        engine,
        event_bus=bus,
        environment="local",
    )
    assert report.total_failed == 0
    assert report.total_wired == 1
    engine.freeze()
    await bus.publish(TICK_TOPIC, None, _tick_wire(now), None)
    with contextlib.suppress(TimeoutError):
        await asyncio.wait_for(got.wait(), timeout=wait_seconds)
    await bus.close()
    return seen


async def test_a_window_tick_publishes_one_request_through_the_runtime() -> None:
    seen = await _drive(DAY + dt.timedelta(hours=3), wait_seconds=30)
    assert len(seen) == 1
    assert b"ask-5ca1ab1e00" in seen[0]


async def test_an_off_window_tick_publishes_nothing_through_the_runtime() -> None:
    seen = await _drive(DAY + dt.timedelta(hours=3, seconds=90), wait_seconds=2)
    assert seen == []
