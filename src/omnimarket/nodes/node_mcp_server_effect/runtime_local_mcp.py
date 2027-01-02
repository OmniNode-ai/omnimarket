# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Shared, contract-discovered MCP transport for a local ONEX runtime.

The runtime composition root supplies active registrations and their handlers.
No network listener is created: MCP is served over the caller's stdio.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import json
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.metadata import PackagePath, entry_points
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Self
from uuid import uuid4

import click
import yaml
from mcp import types
from mcp.server import Server
from mcp.server.stdio import stdio_server
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from omnibase_core.models.events.model_event_envelope import ModelEventEnvelope
from pydantic import BaseModel

from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_registry_projection_rows import (
    HandlerMcpRegistryProjectionRows,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpGrant,
    ModelMcpOverlay,
    ModelMcpToolCallRequest,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import McpServerRefusalError


def _load_model(path: str) -> type[BaseModel]:
    module, _, name = path.rpartition(".")
    model = getattr(importlib.import_module(module), name)
    if not isinstance(model, type) or not issubclass(model, BaseModel):
        raise ValueError(f"Not a model: {path}")
    return model


@dataclass(frozen=True)
class Route:
    name: str
    description: str
    command: str
    completed: str
    failed: str
    timeout: float
    input_model: type[BaseModel]
    output_model: type[BaseModel]
    handler: Any


def _activate_installed(
    providers: dict[type, object], allowed_tools: set[str]
) -> tuple[HandlerMcpRegistryProjectionRows, dict[str, Any]]:
    """Activate installed, exposed contracts that the local profile can bind.

    A local activation exists only after the installed entry point's package
    contains the named contract and its declared builder resolves all required
    protocol providers. The projection is process-local, not the deployed DB.
    """
    from omnibase_core.models.container.model_onex_container import ModelONEXContainer
    from omnibase_core.models.contracts.subcontracts.model_protocol_dependency import (
        ModelProtocolDependency,
    )
    from omnibase_core.resolution import resolve_protocol_dependencies
    from omnibase_core.utils.util_run_coro_sync import run_coro_sync

    container = ModelONEXContainer()
    projections, handlers = [], {}
    contracts_by_dist: dict[str, dict[str, PackagePath]] = {}
    try:
        for protocol, provider in providers.items():
            run_coro_sync(
                container.service_registry.register_instance(protocol, provider)
            )
        for entry in entry_points(group="onex.nodes"):
            module = entry.value.split(":", 1)[0]
            distribution = entry.dist
            if distribution is None:
                continue
            dist_name = distribution.name
            if dist_name not in contracts_by_dist:
                # Reading files parses the wheel RECORD and may stat each member.
                contracts_by_dist[dist_name] = {
                    str(path): path
                    for path in distribution.files or ()
                    if path.name == "contract.yaml"
                }
            relative = module.replace(".", "/") + "/contract.yaml"
            contract_file = contracts_by_dist[dist_name].get(relative)
            if contract_file is None:
                continue
            try:
                contract_text = contract_file.read_text(encoding="utf-8")
            except (FileNotFoundError, IsADirectoryError):
                continue
            contract = yaml.safe_load(contract_text)
            if not isinstance(contract, dict):
                continue
            mcp = contract.get("mcp") or {}
            if not isinstance(mcp, dict) or mcp.get("expose") is not True:
                continue
            tools = mcp.get("tools") or []
            if not any(t.get("tool_name") in allowed_tools for t in tools):
                continue
            node = contract.get("node_name") or contract.get("name")
            if node != entry.name:
                raise ValueError(f"installed node name mismatch: {entry.name}")
            if node in handlers:
                raise ValueError(f"duplicate installed node registration: {node}")
            dependencies = [
                ModelProtocolDependency.model_validate(dep)
                for dep in contract.get("protocol_dependencies", [])
            ]
            try:
                protocol_types = {}
                for dep in dependencies:
                    protocol_module, _, protocol_name = dep.protocol.partition(":")
                    protocol = getattr(
                        importlib.import_module(protocol_module), protocol_name
                    )
                    if dep.required and protocol not in providers:
                        raise LookupError(f"missing required provider: {dep.protocol}")
                    protocol_types[dep.get_bind_name()] = protocol
                resolved = resolve_protocol_dependencies(
                    dependencies, container, node_id=node
                )
                for name, protocol in protocol_types.items():
                    if protocol not in providers:
                        resolved[name] = None
                    elif resolved[name] is not providers[protocol]:
                        raise ValueError(f"incorrect provider resolved for {name}")
            except Exception:
                # A node whose declared requirements do not bind is not active.
                continue
            builder_module, _, builder_name = contract["runtime"]["build"].partition(
                ":"
            )
            if not builder_module.startswith(module + ".") or not builder_name:
                raise ValueError(f"invalid builder for installed node {node}")
            handler = getattr(importlib.import_module(builder_module), builder_name)(
                **resolved
            )
            handlers[node] = handler
            projections.append(
                SimpleNamespace(
                    entity_id=node,
                    current_state=SimpleNamespace(value="active"),
                    capabilities=SimpleNamespace(
                        mcp=SimpleNamespace(
                            expose=True,
                            tools=[SimpleNamespace(**tool) for tool in tools],
                        )
                    ),
                )
            )
    finally:
        container.close()
    return HandlerMcpRegistryProjectionRows(lambda: projections), handlers


class LocalToolAdmission:
    """Apply the same eligibility rule for discovery and admission.

    A host explicitly grants names; empty grants expose nothing. Registrations
    marked inactive or contracts without mcp.expose are never exposed.
    """

    def __init__(self, reader: Any, handlers: dict[str, Any], allowed_tools: set[str]):
        self.overlay = ModelMcpOverlay(allowed_tools=frozenset(allowed_tools))
        # On a local stdio server the host's named allowance is also the caller's
        # grant; without one, write tools are neither listed nor admitted.
        self.grant = ModelMcpGrant(tool_names=self.overlay.allowed_tools)
        self._routes: dict[str, Route] = {}
        self._listing = HandlerMcpToolsList(reader)
        self._admission = HandlerMcpToolCallAdmission(self._listing)
        for tool in self._listing.handle(
            ModelMcpToolsListRequest(overlay=self.overlay, grant=self.grant)
        ).tools:
            self._routes[tool.tool_name] = Route(
                tool.tool_name,
                tool.description,
                tool.command_topic,
                tool.completed_topic,
                tool.failed_topic,
                tool.timeout_seconds,
                _load_model(tool.input_model),
                _load_model(tool.output_model),
                handlers[tool.node_name],
            )

    @classmethod
    def from_installed(
        cls, providers: dict[type, object], allowed_tools: set[str]
    ) -> Self:
        reader, handlers = _activate_installed(providers, allowed_tools)
        return cls(reader, handlers, allowed_tools)

    def list_tools(self) -> list[types.Tool]:
        return [
            types.Tool(
                name=r.name,
                description=r.description,
                input_schema=r.input_model.model_json_schema(),
            )
            for r in self._routes.values()
        ]

    def admit(self, name: str) -> Route:
        self._admission.handle(
            ModelMcpToolCallRequest(
                tool_name=name, overlay=self.overlay, grant=self.grant
            )
        )
        return self._routes[name]


class LocalBusDispatcher:
    """Publish commands and await the matching correlated terminal on ONEX's bus."""

    def __init__(self, registry: LocalToolAdmission):
        self.registry = registry
        self.bus = EventBusInmemory(environment="local", group="mcp-runtime")

    async def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        route = self.registry.admit(name)
        request = route.input_model.model_validate(arguments)
        correlation_id = uuid4()
        terminal: asyncio.Future[dict[str, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        subscriptions = []
        await self.bus.start()

        async def receive(message: Any) -> None:
            envelope = json.loads(message.value)
            if envelope.get("correlation_id") != str(correlation_id) or terminal.done():
                return
            terminal.set_result(
                {
                    "ok": envelope["event_type"] == route.completed,
                    "payload": envelope["payload"],
                }
            )

        async def execute(message: Any) -> None:
            envelope = json.loads(message.value)
            if envelope.get("correlation_id") != str(correlation_id):
                return
            try:
                method = route.handler.handle
                if inspect.iscoroutinefunction(method):
                    result = await method(request)
                else:
                    result = await asyncio.to_thread(method, request)
                payload = route.output_model.model_validate(result).model_dump(
                    mode="json"
                )
                topic = route.completed
            except Exception as exc:
                payload = {"error": str(exc)}
                topic = route.failed
            reply = ModelEventEnvelope[dict[str, Any]](
                payload=payload,
                correlation_id=correlation_id,
                envelope_timestamp=datetime.now(UTC),
                event_type=topic,
                source_tool="local-mcp",
            )
            await self.bus.publish(topic, None, reply.model_dump_json().encode(), None)

        async def dispatch() -> dict[str, Any]:
            for topic, callback in (
                (route.completed, receive),
                (route.failed, receive),
                (route.command, execute),
            ):
                subscriptions.append(
                    await self.bus.subscribe(
                        topic,
                        None,
                        callback,
                        group_id=f"local-mcp-{correlation_id.hex}",
                    )
                )
            envelope = ModelEventEnvelope[Any](
                payload=request,
                correlation_id=correlation_id,
                envelope_timestamp=datetime.now(UTC),
                event_type=route.command,
                source_tool="local-mcp",
            )
            await self.bus.publish(
                route.command, None, envelope.model_dump_json().encode(), None
            )
            return await terminal

        try:
            return await asyncio.wait_for(dispatch(), timeout=route.timeout)
        finally:
            for unsubscribe in reversed(subscriptions):
                await unsubscribe()

    async def close(self) -> None:
        await self.bus.close()


def create_server(
    registry: LocalToolAdmission, dispatcher: LocalBusDispatcher
) -> Server:
    async def list_tools(_ctx: Any, _params: Any) -> types.ListToolsResult:
        return types.ListToolsResult(tools=registry.list_tools())

    async def call_tool(_ctx: Any, params: Any) -> types.CallToolResult:
        try:
            result = await dispatcher.call(params.name, params.arguments or {})
            return types.CallToolResult(
                is_error=not result["ok"],
                content=[
                    types.TextContent(type="text", text=json.dumps(result["payload"]))
                ],
            )
        except (ValueError, TimeoutError, McpServerRefusalError) as exc:
            return types.CallToolResult(
                is_error=True,
                content=[
                    types.TextContent(
                        type="text",
                        text="deadline_exceeded"
                        if isinstance(exc, TimeoutError)
                        else str(exc),
                    )
                ],
            )

    return Server("onex-local", on_list_tools=list_tools, on_call_tool=call_tool)


async def serve_stdio(registry: LocalToolAdmission) -> None:
    dispatcher = LocalBusDispatcher(registry)
    server = create_server(registry, dispatcher)
    try:
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await dispatcher.close()


def _profile(name: str) -> dict[str, Any]:
    profiles = yaml.safe_load(
        files(__package__).joinpath("local_profiles.yaml").read_text(encoding="utf-8")
    )["profiles"]
    if name not in profiles:
        raise ValueError(f"unknown local profile: {name}")
    profile: object = profiles[name]
    if not isinstance(profile, dict):
        raise ValueError(f"invalid local profile: {name}")
    return profile


@click.command(name="mcp-server")
@click.option("--profile", type=click.Choice(["apr"]), required=True)
@click.option("--allow", "allowed", multiple=True, help="Grant a declared tool name")
def mcp_server_group(profile: str, allowed: tuple[str, ...]) -> None:
    """Serve a trusted composed ONEX profile over stdio."""
    if not set(allowed) <= set(_profile(profile)["allowed_tools"]):
        raise click.UsageError("profile does not allow one or more requested tools")
    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
        control_socket_path,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        default_settings_path,
        load_settings,
    )
    from omnimarket.nodes.node_mcp_server_effect.runtime_local_network_guard import (
        exec_guarded,
    )

    settings_path = default_settings_path()
    socket_path = control_socket_path(load_settings(settings_path))
    child = (
        "from omnimarket.nodes.node_mcp_server_effect.runtime_local_mcp "
        "import run_profile; import sys; from pathlib import Path; "
        "run_profile(sys.argv[1], tuple(sys.argv[3:]), settings_path=Path(sys.argv[2]))"
    )
    exec_guarded(
        [sys.executable, "-c", child, profile, str(settings_path), *allowed],
        unix_socket=socket_path,
    )


def run_profile(
    profile: str, allowed: tuple[str, ...], *, settings_path: Path | None = None
) -> None:
    """Run the already-guarded stdio child for the trusted APR profile."""
    config = _profile(profile)
    if not set(allowed) <= set(config["allowed_tools"]):
        raise ValueError("profile does not allow one or more requested tools")
    module, _, name = config["providers"].partition(":")
    provider = getattr(importlib.import_module(module), name)
    registry = LocalToolAdmission.from_installed(
        provider(settings_path=settings_path), set(allowed)
    )
    asyncio.run(serve_stdio(registry))


if __name__ == "__main__":
    mcp_server_group()
