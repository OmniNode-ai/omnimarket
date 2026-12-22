"""Pure generation of one effect node from a sample MCP service description."""

from __future__ import annotations

import yaml

from omnimarket.nodes.node_mcp_adapter_generate_compute.models.model_mcp_adapter_generate_request import (
    ModelMcpAdapterGenerateRequest,
)
from omnimarket.nodes.node_mcp_adapter_generate_compute.models.model_mcp_adapter_generate_result import (
    ModelGeneratedFile,
    ModelMcpAdapterGenerateResult,
)


class HandlerMcpAdapterGenerate:
    """Render the package of one effect node that calls the service through a transport."""

    def handle(
        self, request: ModelMcpAdapterGenerateRequest
    ) -> ModelMcpAdapterGenerateResult:
        stem = f"{request.service_name}_mcp_{request.transport}"
        node_name = f"node_{stem}_effect"
        pascal = "".join(part.capitalize() for part in stem.split("_"))
        files = (
            ("contract.yaml", _contract_yaml(request, node_name, stem, pascal)),
            ("metadata.yaml", _metadata_yaml(node_name)),
            ("__init__.py", _init_py(node_name, stem, pascal)),
            ("models/__init__.py", '"""Models for the generated adapter."""\n'),
            (f"models/model_{stem}_request.py", _request_model_py(pascal)),
            (f"models/model_{stem}_result.py", _result_model_py(pascal)),
            ("handlers/__init__.py", '"""Handlers for the generated adapter."""\n'),
            (f"handlers/handler_{stem}.py", _handler_py(request, stem, pascal)),
        )
        return ModelMcpAdapterGenerateResult(
            correlation_id=request.correlation_id,
            node_name=node_name,
            files=tuple(ModelGeneratedFile(path=p, content=c) for p, c in files),
        )


def _tool_block(request: ModelMcpAdapterGenerateRequest) -> list[dict[str, object]]:
    return [
        {
            "exposed_name": tool.name,
            "upstream_name": tool.name,
            "access_class": request.access_classes.get(tool.name, "destructive"),
            "description": tool.description,
            "input_schema": tool.input_schema,
        }
        for tool in sorted(request.tools, key=lambda t: t.name)
    ]


def _contract_yaml(
    request: ModelMcpAdapterGenerateRequest, node_name: str, stem: str, pascal: str
) -> str:
    topic = stem.replace("_", "-")
    document = {
        "name": node_name,
        "contract_version": {"major": 1, "minor": 0, "patch": 0},
        "node_type": "effect",
        "node_version": {"major": 1, "minor": 0, "patch": 0},
        "node_not_implemented": False,
        "description": (
            f"Generated effect node that calls the {request.service_name} MCP service "
            f"through the {request.transport} client transport."
        ),
        "handler": {
            "module": f"omnimarket.nodes.{node_name}.handlers.handler_{stem}",
            "class": f"Handler{pascal}",
            "input_model": (
                f"omnimarket.nodes.{node_name}.models.model_{stem}_request."
                f"Model{pascal}Request"
            ),
        },
        "descriptor": {
            "node_archetype": "effect",
            "purity": "effectful",
            "idempotent": False,
            "timeout_ms": 60000,
        },
        "mcp_adapter": {
            "service": request.service_name,
            "transport": request.transport,
            "tools": _tool_block(request),
        },
        "event_bus": {
            "subscribe_topics": [f"{request.command_topic_prefix}{topic}-start.v1"],
            "publish_topics": [f"{request.event_topic_prefix}{topic}-completed.v1"],
        },
        "metadata": {
            "transport_type": "kafka",
            "generated_by": "node_mcp_adapter_generate_compute",
        },
    }
    return "---\n" + yaml.safe_dump(document, sort_keys=True)


def _metadata_yaml(node_name: str) -> str:
    return f"""name: {node_name}
version: "1.0.0"
description: "Generated MCP adapter effect node"
entry_points:
  onex.nodes:
    {node_name}: "omnimarket.nodes.{node_name}"
capabilities:
  standalone: true
  full_runtime: false
  requires_network: true
dependencies: []
authors: ["OmniNode Platform Team"]
license: "MIT"
tags: ["generated", "effect", "mcp"]
node_role: "effect"
"""


def _init_py(node_name: str, stem: str, pascal: str) -> str:
    return f'''"""Generated {node_name} package."""

from omnimarket.nodes.{node_name}.handlers.handler_{stem} import Handler{pascal}

__all__ = ["Handler{pascal}"]
'''


def _request_model_py(pascal: str) -> str:
    return f'''"""Generated request model."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Model{pascal}Request(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool: str = Field(..., description="Exposed tool name to call.")
    arguments: dict[str, Any] = Field(default_factory=dict, description="Tool arguments.")
'''


def _result_model_py(pascal: str) -> str:
    return f'''"""Generated result model."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class Model{pascal}Result(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    is_error: bool = Field(default=False, description="True when the call was refused or failed.")
    content: tuple[str, ...] = Field(default=(), description="Text content returned.")
'''


def _handler_py(request: ModelMcpAdapterGenerateRequest, stem: str, pascal: str) -> str:
    tools = tuple(sorted(tool.name for tool in request.tools))
    return f'''"""Generated handler: calls the {request.service_name} MCP service through a transport."""

from __future__ import annotations

from typing import Any, Protocol

from ..models.model_{stem}_request import Model{pascal}Request
from ..models.model_{stem}_result import Model{pascal}Result

TOOLS: tuple[str, ...] = {tools!r}


class ProtocolMcpCallTransport(Protocol):
    """A swappable client transport."""

    def call_tool(self, name: str, arguments: dict[str, Any]) -> tuple[str, ...]: ...


class Handler{pascal}:
    """Refuses a tool the contract does not list; sends nothing upstream for it."""

    def __init__(self, transport: ProtocolMcpCallTransport) -> None:
        self._transport = transport

    def handle(self, request: Model{pascal}Request) -> Model{pascal}Result:
        if request.tool not in TOOLS:
            return Model{pascal}Result(is_error=True, content=("tool_not_listed",))
        return Model{pascal}Result(
            content=self._transport.call_tool(request.tool, request.arguments)
        )
'''


__all__: list[str] = ["HandlerMcpAdapterGenerate"]
