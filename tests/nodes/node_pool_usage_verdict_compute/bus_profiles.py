# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23607: one command -> terminal chain over the in-memory or a real Redpanda bus.

``ONEX_POOL_USAGE_VERDICT_TEST_PROFILE=redpanda`` adds the real-broker leg, on an
isolated, auth-required broker from the existing harness. The leg is not collected
otherwise, and once selected it fails when the broker is unavailable.

The handler is reached through the runtime's own dispatch callback, on the
contract's command and terminal topics (suffixed per run).
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
import yaml
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.event_bus.model_event_message import ModelEventMessage
from omnibase_infra.event_bus.event_bus_kafka import EventBusKafka
from omnibase_infra.event_bus.models.config import ModelKafkaEventBusConfig
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import _make_dispatch_callback

import omnimarket.nodes.node_pool_usage_verdict_compute as node_package
from omnimarket.nodes.node_pool_usage_verdict_compute.handlers.handler_pool_usage_verdict import (
    HandlerPoolUsageVerdict,
)
from omnimarket.nodes.node_pool_usage_verdict_compute.models import (
    ModelPoolUsageResult,
)
from tests.integration.customer_path.redpanda_sasl_harness import (
    resolve_broker,
    stop_redpanda,
)

PROFILE_ENV = "ONEX_POOL_USAGE_VERDICT_TEST_PROFILE"
_PROFILE = os.environ.get(PROFILE_ENV, "inmemory")
if _PROFILE not in {"inmemory", "redpanda"}:
    raise ValueError(f"{PROFILE_ENV} must be inmemory or redpanda")
PROFILES: list[object] = ["inmemory"]
if _PROFILE == "redpanda":
    PROFILES.append(pytest.param("redpanda", marks=pytest.mark.kafka))

CONTRACT_PATH = Path(node_package.__file__).with_name("contract.yaml")


@pytest_asyncio.fixture(params=PROFILES)
async def profile_bus(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[EventBusInmemory | EventBusKafka]:
    bus: EventBusInmemory | EventBusKafka
    broker = None
    if request.param == "redpanda":
        broker = resolve_broker()
    try:
        if broker is None:
            bus = EventBusInmemory()
        else:
            for key, value in broker.env().items():
                monkeypatch.setenv(key, value)
            bus = EventBusKafka(
                config=ModelKafkaEventBusConfig(
                    environment="test",
                    auto_offset_reset="earliest",
                    dead_letter_topic=None,
                ).apply_environment_overrides()
            )
        await bus.start()
        try:
            yield bus
        finally:
            await bus.close()
    finally:
        if broker is not None:
            stop_redpanda(broker)


async def run_chain(
    bus: EventBusInmemory | EventBusKafka, commands: list[str]
) -> tuple[list[ModelPoolUsageResult], list[str]]:
    """Publish ``commands`` in order; the last one must be valid.

    Returns the terminal results and the text of every refusal. One partition
    keeps the order, so the last command's terminal arriving means every earlier
    command has been handled.
    """
    contract = yaml.safe_load(CONTRACT_PATH.read_text())
    discovered = discover_contracts_from_paths([CONTRACT_PATH])
    assert not discovered.errors
    (route,) = discovered.contracts[0].handler_routing.handlers
    dispatch = _make_dispatch_callback(
        HandlerPoolUsageVerdict(), event_model=route.event_model
    )
    suffix = uuid4().hex
    command_topic = f"{contract['runtime_dispatch']['command_topic']}.it-{suffix}"
    terminal_topic = f"{contract['terminal_event']}.it-{suffix}"
    last_correlation_id = json.loads(commands[-1])["correlation_id"]
    results: list[ModelPoolUsageResult] = []
    refusals: list[str] = []
    done = asyncio.Event()

    async def on_command(message: ModelEventMessage) -> None:
        payload = json.loads(message.value)
        try:
            outcome = await dispatch(
                {"payload": payload, "correlation_id": payload["correlation_id"]}
            )
        except Exception as exc:  # the refusal is what the error chain reads
            refusals.append(str(exc))
            return
        assert outcome is not None
        parsed = ModelPoolUsageResult.model_validate(outcome.output_events[0])
        await bus.publish(
            terminal_topic, key=None, value=parsed.model_dump_json().encode()
        )

    async def on_terminal(message: ModelEventMessage) -> None:
        result = ModelPoolUsageResult.model_validate_json(message.value)
        results.append(result)
        if str(result.correlation_id) == last_correlation_id:
            done.set()

    await bus.subscribe(
        terminal_topic, on_message=on_terminal, group_id=f"pool-verdict-out-{suffix}"
    )
    await bus.subscribe(
        command_topic, on_message=on_command, group_id=f"pool-verdict-in-{suffix}"
    )
    for command in commands:
        await bus.publish(command_topic, key=None, value=command.encode())
    await asyncio.wait_for(done.wait(), timeout=45)
    return results, refusals
