# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""List the tools: current row, classed tool, overlay allows, grant covers write and destructive."""

from __future__ import annotations

from omnibase_core.enums.enum_mcp_tool_access_class import EnumMcpToolAccessClass

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_factory,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.overlay_source_store import (
    StoreAllowListSource,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpToolListing,
    ModelMcpToolsListRequest,
    ModelMcpToolsListResult,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)
from omnimarket.nodes.node_mcp_server_effect.ports.protocol_mcp_registry_reader import (
    ProtocolMcpRegistryReader,
)

PACKAGE = "omnimarket.nodes.node_mcp_server_effect"


class HandlerMcpToolsList:
    """One eligibility rule; the code names no tool.

    The runtime hands the handler no argument. The registry reader is the contract's
    declared ``registry`` dependency, built by the factory ``config.registry_factory``
    names; a caller may inject its own reader. The allow list of a request that carries no
    overlay is read from the settings store on every call (OMN-26846), over the contract's
    ``settings`` default; a store that cannot be read refuses ``settings_unreadable``. A request
    that carries an overlay replaces it. A request that carries the caller's grant narrows the
    list to the tools the grant names; the list is per caller.
    """

    def __init__(self, registry: ProtocolMcpRegistryReader | None = None) -> None:
        self._registry: ProtocolMcpRegistryReader = (
            registry
            if registry is not None
            else packaged_factory(PACKAGE, "config", "registry_factory")()
        )

    def handle(self, request: ModelMcpToolsListRequest) -> ModelMcpToolsListResult:
        listed, _ambiguous = self.resolve(request)
        return ModelMcpToolsListResult(tools=tuple(listed.values()))

    def resolve(
        self, request: ModelMcpToolsListRequest
    ) -> tuple[dict[str, ModelMcpToolListing], frozenset[str]]:
        """The caller's listing and the names two eligible rows both expose.

        Listing and admission both read this one answer. An ambiguous name is in
        neither the listing nor reachable; admission refuses it by name.
        """
        try:
            rows = tuple(self._registry.read_registrations())
        except McpServerRefusalError:
            raise
        except Exception as exc:
            raise McpServerRefusalError(
                EnumMcpServerRefusal.REGISTRY_UNREADABLE,
                f"the registry could not be read: {exc}",
            ) from exc
        allowed = (
            request.overlay.allowed_tools
            if request.overlay is not None
            else StoreAllowListSource().read()
        )
        listed: dict[str, ModelMcpToolListing] = {}
        ambiguous: set[str] = set()
        for row in rows:
            if not row.is_current:
                continue
            for tool in row.tools:
                if tool.tool_name not in allowed:
                    continue
                access_class = tool.access_class
                if access_class is None or not _grants(
                    request, tool.tool_name, access_class
                ):
                    continue
                if tool.tool_name in listed or tool.tool_name in ambiguous:
                    listed.pop(tool.tool_name, None)
                    ambiguous.add(tool.tool_name)
                    continue
                listed[tool.tool_name] = ModelMcpToolListing(
                    tool_name=tool.tool_name,
                    node_name=row.node_name,
                    description=tool.description,
                    timeout_seconds=tool.timeout_seconds,
                    input_model=tool.input_model,
                    output_model=tool.output_model,
                    command_topic=tool.command_topic,
                    completed_topic=tool.completed_topic,
                    failed_topic=tool.failed_topic,
                    access_class=access_class,
                )
        return listed, frozenset(ambiguous)


def _grants(
    request: ModelMcpToolsListRequest,
    tool_name: str,
    access_class: EnumMcpToolAccessClass | None,
) -> bool:
    """Whether this caller may see the tool: unclassed never, read by default,
    write and destructive only when the grant names the tool."""
    if access_class is None:
        return False
    if request.grant is None:
        return access_class is EnumMcpToolAccessClass.READ
    return tool_name in request.grant.tool_names
