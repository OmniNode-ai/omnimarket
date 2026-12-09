# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ASGI factory the runtime's contract-owned HTTP mount loads for the MCP server (OMN-26781).

The contract's ``http_mount`` block names ``create_mounted_app``; the runtime calls it with
no argument. The settings it needs are declared under ``config.mount`` in the contract as
the names of environment variables, never as values:

* ``allowed_hosts_env`` / ``allowed_origins_env``: comma lists for the transport's host and
  origin validation (DNS-rebinding protection is required by the transport).
* ``credentials_env``: a JSON list of credentials. Each carries the SHA-256 of the bearer
  value (never the value), the credential, tenant and agent ids, and optionally the tool
  names the credential's grant allows. No credentials configured refuses every caller.

The tool list is the node's own rule: ``HandlerMcpToolsList`` over the registry reader,
narrowed by the caller's grant. A call is admitted on the same rule by
``HandlerMcpToolCallAdmission``. The transport itself is infra's
``TransportMCPStreamableHttp.create_mounted_app``.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import json
import os
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
    packaged_factory,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.overlay_source_store import (
    ProtocolAllowListSource,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpGrant,
    ModelMcpOverlay,
    ModelMcpToolCallRequest,
    ModelMcpToolListing,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import McpServerRefusalError

if TYPE_CHECKING:
    from starlette.datastructures import Headers
    from starlette.types import ASGIApp

PACKAGE = "omnimarket.nodes.node_mcp_server_effect"
_BEARER = "bearer "


class ModelMcpPrincipalIds(BaseModel):
    """The verified identity of one request (the ids infra's principal carries)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    credential_id: UUID
    tenant_id: UUID
    agent_id: UUID


class ModelMcpCredential(BaseModel):
    """One configured credential: the hash of its bearer value and what it may reach."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sha256: str = Field(..., min_length=64, max_length=64)
    credential_id: UUID
    tenant_id: UUID
    agent_id: UUID
    tool_names: frozenset[str] | None = None


def load_credentials(raw: str | None) -> tuple[ModelMcpCredential, ...]:
    """Parse the credentials setting; absent or empty means no caller is known."""
    if not raw or not raw.strip():
        return ()
    return tuple(ModelMcpCredential.model_validate(item) for item in json.loads(raw))


@dataclass(frozen=True)
class McpMountHooks:
    """The three hooks the transport takes, built over one registry reader."""

    authenticate: Callable[[Headers], Awaitable[Any]]
    list_listings: Callable[[Any], tuple[ModelMcpToolListing, ...]]
    admit: Callable[[Any, str], ModelMcpToolListing]


def build_hooks(
    reader: Any,
    credentials: Sequence[ModelMcpCredential],
    overlay: ModelMcpOverlay | None = None,
    allow_list: ProtocolAllowListSource | None = None,
) -> McpMountHooks:
    """Build the hooks; ``reader`` is the node's ``ProtocolMcpRegistryReader``.

    ``allow_list`` is where the allow list is read when ``overlay`` carries none; the default is the settings store.
    """
    tools_list = HandlerMcpToolsList(reader, allow_list)
    admission = HandlerMcpToolCallAdmission(tools_list)
    by_credential = {c.credential_id: c for c in credentials}

    def _grant(principal: Any) -> ModelMcpGrant | None:
        credential = by_credential.get(principal.credential_id)
        if credential is None or credential.tool_names is None:
            return None
        return ModelMcpGrant(tool_names=credential.tool_names)

    async def authenticate(headers: Headers) -> Any:
        presented = headers.get("authorization", "")
        if not presented.lower().startswith(_BEARER):
            return None
        digest = hashlib.sha256(presented[len(_BEARER) :].encode()).hexdigest()
        matched: ModelMcpCredential | None = None
        for credential in credentials:
            if hmac.compare_digest(credential.sha256.lower(), digest):
                matched = credential
        if matched is None:
            return None
        return ModelMcpPrincipalIds(
            credential_id=matched.credential_id,
            tenant_id=matched.tenant_id,
            agent_id=matched.agent_id,
        )

    def list_listings(principal: Any) -> tuple[ModelMcpToolListing, ...]:
        return tools_list.handle(
            ModelMcpToolsListRequest(grant=_grant(principal), overlay=overlay)
        ).tools

    def admit(principal: Any, tool_name: str) -> ModelMcpToolListing:
        return admission.handle(
            ModelMcpToolCallRequest(
                tool_name=tool_name, grant=_grant(principal), overlay=overlay
            )
        ).route

    return McpMountHooks(authenticate, list_listings, admit)


def _split(raw: str | None) -> list[str]:
    return [part.strip() for part in (raw or "").split(",") if part.strip()]


def build_mounted_app(
    *,
    environ: Mapping[str, str] | None = None,
    reader: Any | None = None,
    dispatcher: Any | None = None,
    overlay: ModelMcpOverlay | None = None,
    allow_list: ProtocolAllowListSource | None = None,
) -> ASGIApp:
    """Build the transport app off the runtime event loop."""
    from mcp import types as mcp_types
    from mcp.server.transport_security import TransportSecuritySettings

    # Infra's transport and adapter ship with the runtime image this mount runs in; the
    # published wheel a unit test imports against may predate them, so they load by name.
    transport: Any = importlib.import_module(
        "omnibase_infra.handlers.mcp.transport_streamable_http"
    ).TransportMCPStreamableHttp
    route: Any = importlib.import_module(
        "omnibase_infra.handlers.mcp.mcp_tool_bus_route"
    ).McpToolBusRoute
    principal_model: Any = importlib.import_module(
        "omnibase_infra.models.mcp.model_mcp_principal"
    ).ModelMcpPrincipal
    tool_entry: Any = importlib.import_module(
        "omnibase_core.models.contracts.model_contract_mcp_tool"
    ).ModelContractMcpTool

    env = environ if environ is not None else os.environ
    mount = packaged_contract_value(PACKAGE, "config", "mount")
    registry = (
        reader
        if reader is not None
        else packaged_factory(PACKAGE, "config", "registry_factory")()
    )
    hooks = build_hooks(
        registry,
        load_credentials(env.get(mount["credentials_env"])),
        overlay,
        allow_list,
    )

    async def authenticate(headers: Headers) -> Any:
        ids = await hooks.authenticate(headers)
        return None if ids is None else principal_model(**ids.model_dump())

    async def list_tools(principal: Any) -> list[Any]:
        try:
            listings = hooks.list_listings(principal)
        except McpServerRefusalError as exc:
            raise RuntimeError(str(exc)) from exc
        return [
            route(
                wiring=None,  # definition() never touches the bus
                entry=tool_entry(**listing.model_dump(exclude={"node_name"})),
                source_tool=listing.node_name,
            )
            for listing in listings
        ]

    async def call_tool(
        principal: Any, route: Any, arguments: dict[str, object]
    ) -> Any:
        try:
            hooks.admit(principal, route.name)
        except McpServerRefusalError as exc:
            return mcp_types.CallToolResult(
                is_error=True,
                content=[mcp_types.TextContent(type="text", text=str(exc))],
            )
        if dispatcher is not None:
            try:
                result = await dispatcher.call(route.name, arguments)
                return mcp_types.CallToolResult(
                    is_error=not result["ok"],
                    content=[
                        mcp_types.TextContent(
                            type="text", text=json.dumps(result["payload"])
                        )
                    ],
                )
            except TimeoutError:
                return mcp_types.CallToolResult(
                    is_error=True,
                    content=[
                        mcp_types.TextContent(type="text", text="deadline_exceeded")
                    ],
                )
        return mcp_types.CallToolResult(
            is_error=True,
            content=[
                mcp_types.TextContent(
                    type="text", text="MCP tool dispatcher is not configured"
                )
            ],
        )

    app: ASGIApp = transport.create_mounted_app(
        path=str(mount["path"]),
        authenticate=authenticate,
        list_tools=list_tools,
        call_tool=call_tool,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_split(env.get(mount["allowed_hosts_env"])),
            allowed_origins=_split(env.get(mount["allowed_origins_env"])),
        ),
    )
    return app


def create_mounted_app(
    *,
    environ: Mapping[str, str] | None = None,
    reader: Any | None = None,
    dispatcher: Any | None = None,
    overlay: ModelMcpOverlay | None = None,
    allow_list: ProtocolAllowListSource | None = None,
) -> ASGIApp:
    """The runtime's no-argument factory: an ASGI app that builds the real one lazily.

    The runtime calls this on its event loop at boot, and importing the MCP SDK there held
    the loop past the boot check's bound. The real app is built in a worker thread on the
    lifespan startup, so a build failure still fails the mount's startup.
    """
    built: ASGIApp | None = None

    async def serve(scope: Any, receive: Any, send: Any) -> None:
        nonlocal built
        if built is None:
            built = await asyncio.to_thread(
                build_mounted_app,
                environ=environ,
                reader=reader,
                dispatcher=dispatcher,
                overlay=overlay,
                allow_list=allow_list,
            )
        await built(scope, receive, send)

    return serve
