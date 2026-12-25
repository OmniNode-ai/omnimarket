# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab ssh probe node declares the bus route a demand reaches it by, and the grants that route needs (OMN-25456)."""

from __future__ import annotations

import asyncio
import json
from importlib.resources import files
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_infra.event_bus.models.model_event_message import ModelEventMessage
from omnibase_infra.runtime.auto_wiring.discovery import discover_contracts_from_paths
from omnibase_infra.runtime.auto_wiring.handler_wiring import wire_from_manifest
from omnibase_infra.runtime.message_dispatch_engine import MessageDispatchEngine

from omnimarket.nodes.node_lab_ssh_probe_compute.models import ModelLabSshProbeScript
from tests.nodes.node_lab_ssh_probe_compute.probe_world import (
    home,
    request,
    row,
    run_probe,
)

NAME = "node_lab_ssh_probe_compute"
COMMAND = "onex.cmd.omnimarket.lab-ssh-probe-requested.v1"
TERMINAL = "onex.evt.omnimarket.lab-ssh-probe-rendered.v1"


def _contract() -> dict[str, Any]:
    return yaml.safe_load(
        files(f"omnimarket.nodes.{NAME}").joinpath("contract.yaml").read_text()
    )


def test_the_runtime_principal_is_granted_exactly_the_route_it_serves() -> None:
    grants = _contract()["broker_acl_grants"]
    assert [g["principal"] for g in grants] == ["${ONEX_ACL_RUNTIME_PRINCIPAL}"]
    pairs = {(g["name"], g["operation"]) for g in grants[0]["grants"]}
    assert pairs == {
        (COMMAND, "READ"),
        (COMMAND, "DESCRIBE"),
        (TERMINAL, "WRITE"),
        (TERMINAL, "DESCRIBE"),
    }


def test_a_demand_names_one_command_topic_and_the_node_stays_pure() -> None:
    contract = _contract()
    assert contract["runtime_dispatch"]["command_topic"] == COMMAND
    assert contract["event_bus"]["subscribe_topics"] == [COMMAND]
    assert contract["descriptor"]["side_effects"] == []
    assert contract["descriptor"]["runtime_profiles"] == ["effects"]


async def test_runtime_command_publishes_correlated_terminal() -> None:
    """Dispatch a demand through the runtime and exercise the returned probe."""
    contract_path = Path(str(files(f"omnimarket.nodes.{NAME}") / "contract.yaml"))
    manifest = discover_contracts_from_paths([contract_path])
    assert not manifest.errors
    assert [contract.name for contract in manifest.contracts] == [NAME]

    bus = EventBusInmemory(environment="local", group="lab-ssh-probe-wiring")
    responses: asyncio.Queue[dict[str, object]] = asyncio.Queue()

    async def collect(message: ModelEventMessage) -> None:
        await responses.put(json.loads(message.value))

    await bus.start()
    try:
        await bus.subscribe(
            TERMINAL, group_id="lab-ssh-probe-results", on_message=collect
        )
        engine = MessageDispatchEngine()
        report = await wire_from_manifest(
            manifest, engine, event_bus=bus, environment="local"
        )
        assert report.total_wired == 1, report
        assert report.results[0].topics_subscribed == (COMMAND,)
        engine.freeze()

        payload = request(
            "probe-self",
            (row("probe-self", "probe-self"), row("probe-peer", "probe-peer")),
        )
        correlation_id = uuid4()
        envelope = ModelEventEnvelope[object](
            payload=payload.model_dump(mode="json"),
            correlation_id=correlation_id,
            source_tool="onex.run-node",
            target_tool=NAME,
        )
        await bus.publish(COMMAND, None, envelope.model_dump_json().encode(), None)
        event = await asyncio.wait_for(responses.get(), timeout=5)
        assert event["correlation_id"] == str(correlation_id)
    finally:
        await bus.close()

    result = ModelLabSshProbeScript.model_validate(event["payload"])
    assert result.peers == ("probe-peer",)
    top, env = home(("probe-peer",))
    assert (
        run_probe(result.script, top, env) == "PARITY-CAP lab-ssh ok reached:probe-peer"
    )
