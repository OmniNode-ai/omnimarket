# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex mcp-adapter generate`` sends one request to node_mcp_adapter_generate_compute (OMN-27843).

The node's real handler answers on an in-memory bus: the command topic it subscribes to and the terminal topic it
publishes are the ones its contract declares, so a topic the CLI sends on that the node does not read fails here.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator, Callable
from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml
from click.testing import CliRunner
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolBusMessage,
    ProtocolLabRunBus,
    event_type_for,
)
from omnimarket.handlers.mcp_adapter import mcp_adapter_cli as cli
from omnimarket.lab_work.bus import _bytes
from omnimarket.nodes.node_mcp_adapter_generate_compute.handlers.handler_mcp_adapter_generate import (
    HandlerMcpAdapterGenerate,
)
from omnimarket.nodes.node_mcp_adapter_generate_compute.models.model_mcp_adapter_generate_request import (
    ModelMcpAdapterGenerateRequest,
)

pytestmark = pytest.mark.unit

NODE = "omnimarket.nodes.node_mcp_adapter_generate_compute"
SAMPLE = {
    "service_name": "weather",
    "command_topic_prefix": "onex.cmd.weather",
    "event_topic_prefix": "onex.evt.weather",
    "tools": [{"name": "get_forecast", "description": "Forecast for a city"}],
    "access_classes": {"get_forecast": "read"},
}


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(
        resources.files(NODE).joinpath("contract.yaml").read_text("utf-8")
    )
    assert isinstance(loaded, dict)
    return loaded


def test_the_cli_topics_are_the_nodes_own_contract_topics() -> None:
    contract = _contract()
    topics = cli.load_topics()
    assert [topics.command] == contract["event_bus"]["subscribe_topics"]
    assert [topics.success] == contract["event_bus"]["publish_topics"]


async def _node_answers(bus: EventBusInmemory, answer: bool) -> None:
    topics = cli.load_topics()

    async def on_command(message: ProtocolBusMessage) -> None:
        if not answer:
            return
        raw = json.loads(message.value)
        request = ModelMcpAdapterGenerateRequest.model_validate(raw["payload"])
        result = HandlerMcpAdapterGenerate().handle(request)
        envelope = ModelEventEnvelope[dict[str, object]](
            payload=result.model_dump(mode="json"),
            correlation_id=request.correlation_id,
            parent_envelope_id=raw["envelope_id"],
            event_type=event_type_for(topics.success),
        )
        await bus.publish(
            topics.success, str(request.correlation_id).encode(), _bytes(envelope)
        )

    await bus.subscribe(
        topics.command, on_message=on_command, group_id="mcp-adapter-test"
    )


def _invoke(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    body: dict[str, object],
    *,
    answer: bool = True,
    extra: tuple[str, ...] = (),
) -> Any:
    @contextlib.asynccontextmanager
    async def open_bus(_opts: dict[str, object]) -> AsyncIterator[ProtocolLabRunBus]:
        bus = EventBusInmemory(environment="local", group="cli-test")
        await bus.start()
        await _node_answers(bus, answer)
        try:
            yield bus
        finally:
            await bus.close()

    monkeypatch.setattr(cli, "_open_bus", open_bus)
    request_file = tmp_path / "request.json"
    request_file.write_text(json.dumps(body), encoding="utf-8")
    return CliRunner().invoke(
        cli.mcp_adapter_group,
        [
            "generate",
            "--bus",
            "inmemory",
            "--request-file",
            str(request_file),
            *extra,
        ],
    )


def test_generate_sends_the_request_and_prints_the_generated_package(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path, SAMPLE)
    assert result.exit_code == 0, result.output
    answer = json.loads(result.stdout.splitlines()[-1])
    assert answer["status"] == "generated"
    assert answer["node_name"] == "node_weather_mcp_streamable_http_effect"
    assert "contract.yaml" in answer["files"]


def test_a_node_that_never_answers_reads_as_no_terminal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _invoke(
        monkeypatch, tmp_path, SAMPLE, answer=False, extra=("--timeout-s", "0.2")
    )
    assert result.exit_code == cli.EXIT_NO_TERMINAL
    assert json.loads(result.stdout.splitlines()[-1])["status"] == "no_terminal"


def test_a_request_the_model_refuses_is_a_usage_error_and_sends_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    result = _invoke(monkeypatch, tmp_path, {**SAMPLE, "tools": []})
    assert result.exit_code == 2
    assert "tools" in result.output


def test_the_group_is_registered_as_an_onex_command() -> None:
    from importlib.metadata import entry_points

    registered: Callable[[], Any] | None = None
    for entry in entry_points(group="onex.cli"):
        if entry.name == "mcp-adapter":
            registered = entry.load
    assert registered is not None
    assert registered() is cli.mcp_adapter_group
