# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Acceptance of OMN-26781: the MCP server node lists exposed, active nodes."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpOverlay,
    ModelMcpRegistryRow,
    ModelMcpToolEntry,
    ModelMcpToolsListRequest,
)

_ACTIVE = EnumMcpRegistrationState.ACTIVE


def _entry(name: str) -> ModelMcpToolEntry:
    return ModelMcpToolEntry(
        tool_name=name,
        description=f"{name} tool",
        timeout_seconds=30,
        input_model=f"pkg.models.{name.title()}Input",
        output_model=f"pkg.models.{name.title()}Output",
        command_topic=f"onex.cmd.test.{name}.v1",
        completed_topic=f"onex.evt.test.{name}-completed.v1",
        failed_topic=f"onex.evt.test.{name}-failed.v1",
        access_class="read",
    )


class _Reader:
    def __init__(self, rows: list[ModelMcpRegistryRow]) -> None:
        self._rows = rows

    def read_registrations(self) -> list[ModelMcpRegistryRow]:
        return self._rows


def _listed(rows: list[ModelMcpRegistryRow], allowed: set[str]) -> dict[str, str]:
    result = HandlerMcpToolsList(_Reader(rows)).handle(
        ModelMcpToolsListRequest(overlay=ModelMcpOverlay(allowed_tools=allowed))
    )
    return {t.tool_name: t.input_model for t in result.tools}


@pytest.mark.unit
def test_mcp_server_lists_exposed_active_nodes_with_declared_input_schema() -> None:
    rows = [
        ModelMcpRegistryRow(
            node_name="n1", state=_ACTIVE, expose=True, tools=(_entry("alpha"),)
        ),
        ModelMcpRegistryRow(
            node_name="n2", state=_ACTIVE, expose=True, tools=(_entry("beta"),)
        ),
    ]
    assert _listed(rows, {"alpha", "beta"}) == {
        "alpha": "pkg.models.AlphaInput",
        "beta": "pkg.models.BetaInput",
    }


@pytest.mark.unit
def test_mcp_server_hides_inactive_and_unexposed_nodes() -> None:
    rows = [
        ModelMcpRegistryRow(
            node_name="live", state=_ACTIVE, expose=True, tools=(_entry("alpha"),)
        ),
        ModelMcpRegistryRow(
            node_name="expired",
            state=EnumMcpRegistrationState.LIVENESS_EXPIRED,
            expose=True,
            tools=(_entry("beta"),),
        ),
        ModelMcpRegistryRow(
            node_name="hidden", state=_ACTIVE, expose=False, tools=(_entry("gamma"),)
        ),
    ]
    assert list(_listed(rows, {"alpha", "beta", "gamma"})) == ["alpha"]
