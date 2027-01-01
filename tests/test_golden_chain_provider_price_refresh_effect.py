# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Runtime tick -> the providers' public lists -> the table -> one run event (OMN-26688 AC20).

Every tick goes through the runtime's own wiring and an in-memory bus. Made here are the
clock, the three providers' answers and the table; tests/integration/
node_provider_price_refresh_effect drives the real SQL on a real database.

Failure modes, listed before the tests. A tick arrives every second:
  T1  a tick asks a provider or the database although nothing is due, or a restart reads again
  T2  a skipped tick sends a result or writes a log line, 86,400 times a day
  T3  a tick starts a second read beside one that still runs
  T4  a refused read is tried again each second, or never
  T5  one refusing provider costs the other two their new prices, or nobody is told
  T6  a price that varies, or that no run can be counted at, is stored as a price;
      a price that the list does not state is stored as 0
  T7  a request carries a key
  T8  a clock that was once ahead stops the reads for as long as it was ahead
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections import Counter
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.runtime.auto_wiring import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.models.schedule_trigger.model_schedule_trigger import (
    ModelScheduleRunEvent,
)
from omnimarket.nodes.node_provider_price_refresh_effect.handlers import (
    handler_provider_price_refresh as node,
)
from omnimarket.nodes.node_provider_price_refresh_effect.models import (
    ModelProviderListedPrice,
    ModelProviderPriceStoreRequest,
    ModelProviderPriceStoreResult,
)

pytestmark = [pytest.mark.unit, pytest.mark.timeout(300)]

CONTRACT = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_provider_price_refresh_effect/contract.yaml"
)
TICK_TOPIC = "onex.intent.platform.runtime-tick.v1"
RUN_TOPIC = "onex.evt.omnimarket.schedule-run.v1"
PROVIDERS = {
    "https://openrouter.ai/api/v1/models": "openrouter",
    "https://opencode.ai/inference/v1/models": "opencode",
    "https://opencode.ai/inference/go/v1/models": "opencode-go",
}
START = datetime(2026, 12, 31, 6, tzinfo=UTC)
SIX_HOURS = 6 * 60 * 60
HALF_HOUR = 30 * 60
Prices = tuple[Any, Any]


def _row(provider: str, model: str, prices: Prices) -> dict[str, Any]:
    """One model as this provider's own list states it; None leaves the price out."""
    price_in, price_out = prices
    if provider == "openrouter":
        stated = {"prompt": price_in, "completion": price_out}
        return {
            "id": model,
            "context_length": 1000,
            "pricing": {side: p for side, p in stated.items() if p is not None},
        }
    text = {"input": price_in, "output": price_out}
    return {
        "id": model,
        "type": "chat",
        "api": "openai",
        "owned_by": "opencode",
        "cost": {"text": {k: {"price": p} for k, p in text.items() if p is not None}},
    }


class _World:
    """The clock, the providers and the table: what outlives a restart of the program."""

    def __init__(self) -> None:
        self.now = START
        self.lists: dict[str, dict[str, Prices]] = {
            "openrouter": {"m": ("0.0000004", "0.0000008")},
            "opencode": {"m": (1.2, 2.4)},
            "opencode-go": {"m": (2, 4)},
        }
        self.requests: list[tuple[str, dict[str, str]]] = []
        self.refusing: set[str] = set()
        self.rows: dict[tuple[str, str], tuple[ModelProviderListedPrice, datetime]] = {}
        self.questions = 0
        self.clock_reads = 0
        self.database_refuses = False
        self.database_breaks = False
        self.refused_lists: set[str] = set()
        self.held = threading.Event()
        self.held.set()

    def clock(self) -> datetime:
        self.clock_reads += 1
        return self.now

    # -- the providers -------------------------------------------------------

    def answer(
        self, *, url: str, extra_headers: Mapping[str, str] | None = None, **_: Any
    ) -> dict[str, Any]:
        provider = PROVIDERS[url]
        self.requests.append((provider, dict(extra_headers or {})))
        assert self.held.wait(30), "the test never let the provider answer"
        if provider in self.refusing:
            request = httpx.Request("GET", url)
            raise httpx.HTTPStatusError(
                "refused",
                request=request,
                response=httpx.Response(503, request=request),
            )
        models = self.lists[provider]
        return {"data": [_row(provider, name, p) for name, p in models.items()]}

    def asked(self) -> dict[str, int]:
        return dict(Counter(provider for provider, _ in self.requests))

    # -- the table, in the form of the node's own store ----------------------

    def handle(
        self, request: ModelProviderPriceStoreRequest
    ) -> ModelProviderPriceStoreResult:
        if self.database_breaks:
            raise RuntimeError("nobody expected this")
        if not request.lists:
            self.questions += 1
            if self.database_refuses:
                return ModelProviderPriceStoreResult(refused={"database": "Refusal"})
            newest: dict[str, datetime] = {}
            for (provider, _), (_, read_at) in self.rows.items():
                if read_at > request.read_at:
                    continue
                newest[provider] = max(read_at, newest.get(provider, read_at))
            return ModelProviderPriceStoreResult(newest_reads=newest)
        refused = {p: "Refusal" for p in request.lists if self.database_refuses}
        for provider in request.lists.keys() - self.refused_lists - refused.keys():
            for model in request.lists[provider]:
                self.rows[provider, model.model_id] = (model, request.read_at)
        refused |= dict.fromkeys(request.lists.keys() & self.refused_lists, "Refusal")
        return ModelProviderPriceStoreResult(refused=refused)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> Iterator[_World]:
    made = _World()
    monkeypatch.setattr(byok_model_discovery, "get_models_json", made.answer)
    monkeypatch.setattr(node.HandlerProviderPriceRefresh, "store", made)
    monkeypatch.setattr(
        node.HandlerProviderPriceRefresh, "clock", staticmethod(made.clock)
    )
    yield made
    made.held.set()


class _Program:
    """One start of the program: the node behind the runtime's wiring on its own bus."""

    def __init__(self, world: _World, bus: EventBusInmemory) -> None:
        self.world, self.bus, self.sent = world, bus, 0

    async def tick(self, second: int) -> None:
        self.world.now = now = START + timedelta(seconds=second)
        self.sent += 1
        tick = ModelRuntimeTick(
            now=now,
            tick_id=uuid4(),
            sequence_number=self.sent,
            scheduled_at=now,
            correlation_id=uuid4(),
            scheduler_id="price-refresh-test",
            tick_interval_ms=1000,
        )
        envelope = ModelEventEnvelope[object](
            payload=tick.model_dump(mode="json"), correlation_id=tick.correlation_id
        )
        await self.bus.publish(
            TICK_TOPIC, None, envelope.model_dump_json().encode(), None
        )

    async def runs(self) -> list[ModelScheduleRunEvent]:
        """The run events; nothing else but ticks may be on the bus, no failed message."""
        history = await self.bus.get_event_history(limit=100_000)
        topics = Counter(message.topic for message in history)
        ticks = topics.pop(TICK_TOPIC)
        assert ticks == self.sent
        assert set(topics) <= {RUN_TOPIC}, topics
        return [
            ModelEventEnvelope[ModelScheduleRunEvent]
            .model_validate_json(message.value)
            .payload
            for message in history
            if message.topic == RUN_TOPIC
        ]


async def _start(world: _World) -> _Program:
    """The wiring makes a new handler, which knows only what the table holds."""
    manifest = discover_contracts_from_paths([CONTRACT])
    assert manifest.total_errors == 0, manifest.errors
    bus = EventBusInmemory(
        environment="test", group="price-refresh", max_history=100_000
    )
    await bus.start()
    engine = MessageDispatchEngine()
    report = await wire_from_manifest(
        manifest, engine, event_bus=bus, environment="test"
    )
    assert (report.total_wired, report.total_failed) == (1, 0)
    engine.freeze()
    return _Program(world, bus)


@pytest.mark.timeout(900)  # 21,600 ticks through the wiring; 84 s on a busy computer
@pytest.mark.asyncio
async def test_six_hours_of_ticks_and_a_restart_read_each_list_once(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """T1, T2: 21,600 ticks, one each second."""
    caplog.set_level(logging.INFO, logger=node.__name__)
    first = await _start(world)
    await first.tick(0)

    def lines() -> int:
        return sum(record.name == node.__name__ for record in caplog.records)

    said = lines()
    assert said, "a read that was made is told"
    for second in range(1, SIX_HOURS // 2):
        await first.tick(second)
    second_start = await _start(world)
    for second in range(SIX_HOURS // 2, SIX_HOURS):
        await second_start.tick(second)

    assert world.asked() == {"openrouter": 1, "opencode": 1, "opencode-go": 1}
    assert world.questions == 2, "one question to the table for each start"
    assert [run.outcome for run in await first.runs()] == ["completed"]
    assert await second_start.runs() == []
    assert lines() == said, "a skipped tick wrote a log line"

    await second_start.tick(SIX_HOURS)
    assert world.asked() == {"openrouter": 2, "opencode": 2, "opencode-go": 2}
    assert world.questions == 2
    assert {read_at for _, read_at in world.rows.values()} == {world.now}
    await first.bus.close()
    await second_start.bus.close()


@pytest.mark.asyncio
async def test_ticks_during_a_slow_read_start_no_second_one(world: _World) -> None:
    """T3."""
    program = await _start(world)
    world.held.clear()
    ticks = [asyncio.create_task(program.tick(0))]
    while not world.requests:
        await asyncio.sleep(0.01)
    # The last one comes after the time at which a failed read is tried again.
    for second in (1, 2, 3, HALF_HOUR + 1):
        ticks.append(asyncio.create_task(program.tick(second)))
    while world.clock_reads < len(ticks):
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.5)
    assert len(world.requests) == 1, "the first provider has not answered yet"
    world.held.set()
    await asyncio.gather(*ticks)
    assert world.asked() == {"openrouter": 1, "opencode": 1, "opencode-go": 1}
    assert len(await program.runs()) == 1
    await program.bus.close()


@pytest.mark.asyncio
async def test_a_refusing_provider_is_tried_again_after_half_an_hour_alone(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """T4, T5: the other two are new, its earlier row and time stay, and it is told."""
    earlier = START - timedelta(days=1)
    old = ModelProviderListedPrice(
        model_id="m", input_usd_per_million=Decimal(9), output_usd_per_million=None
    )
    world.rows["opencode", "m"] = (old, earlier)
    world.refusing = {"opencode"}
    program = await _start(world)
    for second in range(HALF_HOUR):
        await program.tick(second)
    assert world.asked() == {"openrouter": 1, "opencode": 1, "opencode-go": 1}
    assert world.rows["opencode", "m"] == (old, earlier)
    assert world.rows["openrouter", "m"][1] == START
    assert world.rows["opencode-go", "m"][1] == START
    [run] = await program.runs()
    assert run.outcome == "failed"
    assert "opencode:" in run.detail
    assert "openrouter:" not in run.detail
    assert [r.levelno for r in caplog.records if r.name == node.__name__].count(
        logging.WARNING
    ) == 1

    world.refusing = set()
    await program.tick(HALF_HOUR)
    assert world.asked() == {"openrouter": 1, "opencode": 2, "opencode-go": 1}
    assert world.rows["opencode", "m"][1] == world.now
    assert (await program.runs())[-1].outcome == "completed"
    await program.bus.close()


@pytest.mark.asyncio
async def test_a_list_without_a_model_is_a_refusal(world: _World) -> None:
    """T5: an empty answer does not count as a read of the prices."""
    world.lists["opencode-go"] = {}
    program = await _start(world)
    await program.tick(0)
    [run] = await program.runs()
    assert (run.outcome, "opencode-go:" in run.detail) == ("failed", True)
    await program.tick(HALF_HOUR)
    assert world.asked() == {"openrouter": 1, "opencode": 1, "opencode-go": 2}
    await program.bus.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("refuses", ["the question", "the write"])
async def test_a_refusing_database_is_tried_again_after_half_an_hour(
    world: _World,
    caplog: pytest.LogCaptureFixture,
    refuses: str,
) -> None:
    """T4: neither the providers nor the database are asked before."""
    world.database_refuses = refuses == "the question"
    program = await _start(world)
    if refuses == "the write":
        world.held.clear()
        first = asyncio.create_task(program.tick(0))
        while not world.requests:
            await asyncio.sleep(0.01)
        world.database_refuses = True
        world.held.set()
        await first
    lists_read = 0 if refuses == "the question" else 3
    for second in range(1 if lists_read else 0, HALF_HOUR):
        await program.tick(second)
    assert len(world.requests) == lists_read
    assert world.questions == 1
    [run] = await program.runs()
    assert run.outcome == "failed"
    assert "Refusal" in run.detail

    world.database_refuses = False
    await program.tick(HALF_HOUR)
    assert len(world.requests) == lists_read + 3
    assert len(world.rows) == 3
    assert (await program.runs())[-1].outcome == "completed"
    await program.bus.close()


@pytest.mark.asyncio
async def test_a_list_that_the_database_refuses_is_read_again_alone(
    world: _World,
) -> None:
    """T4, T5: it does not count as renewed, and it is told."""
    world.refused_lists = {"opencode"}
    program = await _start(world)
    await program.tick(0)
    [run] = await program.runs()
    assert (run.outcome, run.detail) == ("failed", "opencode: Refusal")
    world.refused_lists = set()
    await program.tick(HALF_HOUR)
    assert world.asked() == {"openrouter": 1, "opencode": 2, "opencode-go": 1}
    assert world.rows["opencode", "m"][1] == world.now
    await program.bus.close()


@pytest.mark.asyncio
async def test_an_answer_that_nobody_expected_costs_no_other_list(
    world: _World,
) -> None:
    """T5: a price of 400 digits is no float, and the reader of the list raises."""
    world.lists["openrouter"] = {"m": (int("9" * 400), 1)}
    program = await _start(world)
    await program.tick(0)
    [run] = await program.runs()
    assert (run.outcome, run.detail) == ("failed", "openrouter: OverflowError")
    assert {provider for provider, _ in world.rows} == {"opencode", "opencode-go"}
    await program.bus.close()


@pytest.mark.asyncio
async def test_an_error_that_nobody_expected_does_not_repeat_each_second(
    world: _World,
) -> None:
    """T4: the time of the next try is set before any work."""
    program = await _start(world)
    world.database_breaks = True
    await program.tick(0)
    world.database_breaks = False
    for second in range(1, HALF_HOUR):
        await program.tick(second)
    assert (world.questions, world.requests) == (0, [])
    await program.tick(HALF_HOUR)
    assert world.asked() == {"openrouter": 1, "opencode": 1, "opencode-go": 1}
    await program.bus.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("restarts", [False, True])
async def test_a_clock_that_was_ahead_costs_one_read_and_stops_none(
    world: _World, restarts: bool
) -> None:
    """T8: read with the clock 30 days ahead, which is then put right."""
    program = await _start(world)
    await program.tick(30 * 24 * 60 * 60)
    gone, ahead = world.rows["opencode", "m"]
    world.rows["opencode", "gone"] = (gone, ahead)
    if restarts:
        await program.bus.close()
        program = await _start(world)
    for second in range(60):
        await program.tick(second)
    assert world.asked() == {"openrouter": 2, "opencode": 2, "opencode-go": 2}
    assert world.rows["opencode", "m"][1] == START
    await program.bus.close()
    program = await _start(world)
    await program.tick(60)
    assert world.asked() == {"openrouter": 2, "opencode": 2, "opencode-go": 2}
    await program.tick(SIX_HOURS)
    assert world.asked() == {"openrouter": 3, "opencode": 3, "opencode-go": 3}
    await program.bus.close()


@pytest.mark.asyncio
async def test_only_a_price_that_a_run_can_be_counted_at_is_stored(
    world: _World,
) -> None:
    """T6. The prices of OpenRouter are per token, those of OpenCode per million."""
    world.lists["openrouter"] = {
        "both": ("0.00000006", "0.00000196"),
        "varies": ("-1", "-1"),
        "one": ("0.000001", None),
        "none": (None, None),
        "free": ("0", "0"),
        "endless": ("1e999", "0.000001"),
    }
    world.lists["opencode"] = {"no-number": (float("nan"), 2.4), "both": (0.1, 0.3)}
    program = await _start(world)
    await program.tick(0)
    stored = {
        key: (price.input_usd_per_million, price.output_usd_per_million)
        for key, (price, _) in world.rows.items()
    }
    assert stored == {
        ("openrouter", "both"): (Decimal("0.06"), Decimal("1.96")),
        ("openrouter", "varies"): (None, None),
        ("openrouter", "one"): (Decimal(1), None),
        ("openrouter", "none"): (None, None),
        ("openrouter", "free"): (Decimal(0), Decimal(0)),
        ("openrouter", "endless"): (None, Decimal(1)),
        ("opencode", "no-number"): (None, Decimal("2.4")),
        ("opencode", "both"): (Decimal("0.1"), Decimal("0.3")),
        ("opencode-go", "m"): (Decimal(2), Decimal(4)),
    }
    assert world.rows["openrouter", "both"][0].context_tokens == 1000
    await program.bus.close()


@pytest.mark.asyncio
async def test_no_request_carries_a_key(world: _World) -> None:
    """T7."""
    program = await _start(world)
    await program.tick(0)
    assert len(world.requests) == 3
    for _, headers in world.requests:
        assert {name.lower() for name in headers}.isdisjoint(
            {"authorization", "x-api-key", "x-goog-api-key"}
        )
        assert not any("key" in value.lower() for value in headers.values())
    await program.bus.close()
