# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Caller grant and call admission of node_mcp_server_effect (OMN-15920, plan PR 4).

One eligibility rule serves the list and every call: the registration is ACTIVE, the
contract exposes the tool, the overlay allow list names it, and, when the caller carries
a grant, the grant names it too. A tool the caller cannot see refuses a direct call by one
name that discloses nothing about which condition failed.
"""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpGrant,
    ModelMcpOverlay,
    ModelMcpRegistryRow,
    ModelMcpToolCallAdmission,
    ModelMcpToolCallRequest,
    ModelMcpToolEntry,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)

A = EnumMcpRegistrationState.ACTIVE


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
    def __init__(self, rows: Sequence[ModelMcpRegistryRow] | Exception) -> None:
        self._rows = rows

    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        if isinstance(self._rows, Exception):
            raise self._rows
        return self._rows


ROWS = (
    ModelMcpRegistryRow(
        node_name="n1", state=A, expose=True, tools=(_entry("send"), _entry("read"))
    ),
    ModelMcpRegistryRow(
        node_name="n2", state=A, expose=True, tools=(_entry("only_a"),)
    ),
)
OVERLAY = ModelMcpOverlay(allowed_tools={"send", "read", "only_a"})
GRANT_A = ModelMcpGrant(tool_names={"send", "read", "only_a"})
GRANT_B = ModelMcpGrant(tool_names={"send", "read"})


def _names(grant: ModelMcpGrant | None) -> list[str]:
    result = HandlerMcpToolsList(_Reader(ROWS)).handle(
        ModelMcpToolsListRequest(overlay=OVERLAY, grant=grant)
    )
    return [t.tool_name for t in result.tools]


def _admit(
    tool: str,
    grant: ModelMcpGrant | None,
    rows: Sequence[ModelMcpRegistryRow] | Exception = ROWS,
) -> ModelMcpToolCallAdmission:
    handler = HandlerMcpToolCallAdmission(HandlerMcpToolsList(_Reader(rows)))
    return handler.handle(
        ModelMcpToolCallRequest(tool_name=tool, overlay=OVERLAY, grant=grant)
    )


@pytest.mark.unit
def test_list_is_per_caller_a_tool_only_a_grant_names_is_listed_for_that_caller() -> (
    None
):
    assert _names(GRANT_A) == ["send", "read", "only_a"]
    assert _names(GRANT_B) == ["send", "read"]


@pytest.mark.unit
def test_an_empty_grant_lists_nothing_and_no_grant_leaves_the_overlay_alone() -> None:
    assert _names(ModelMcpGrant(tool_names=set())) == []
    assert _names(None) == ["send", "read", "only_a"]


@pytest.mark.unit
def test_a_grant_cannot_add_a_tool_the_overlay_denies() -> None:
    result = HandlerMcpToolsList(_Reader(ROWS)).handle(
        ModelMcpToolsListRequest(
            overlay=ModelMcpOverlay(allowed_tools={"send"}), grant=GRANT_A
        )
    )
    assert [t.tool_name for t in result.tools] == ["send"]


@pytest.mark.unit
def test_admission_returns_the_declared_route_for_a_listed_tool() -> None:
    admitted = _admit("send", GRANT_B)
    route = admitted.route
    assert route.node_name == "n1"
    assert route.command_topic == "onex.cmd.test.send.v1"
    assert route.completed_topic == "onex.evt.test.send-completed.v1"
    assert route.failed_topic == "onex.evt.test.send-failed.v1"
    assert route.timeout_seconds == 30


@pytest.mark.unit
def test_a_tool_the_caller_cannot_see_refuses_a_direct_call() -> None:
    with pytest.raises(McpServerRefusalError) as exc:
        _admit("only_a", GRANT_B)
    assert exc.value.refusal is EnumMcpServerRefusal.TOOL_NOT_LISTED


@pytest.mark.unit
def test_unknown_unallowed_and_ungranted_tools_refuse_alike() -> None:
    messages = set()
    for tool, overlay in (
        ("nope", OVERLAY),
        ("only_a", ModelMcpOverlay(allowed_tools={"send"})),
        ("only_a", OVERLAY),
    ):
        handler = HandlerMcpToolCallAdmission(HandlerMcpToolsList(_Reader(ROWS)))
        grant = GRANT_B if overlay is OVERLAY else GRANT_A
        with pytest.raises(McpServerRefusalError) as exc:
            handler.handle(
                ModelMcpToolCallRequest(tool_name=tool, overlay=overlay, grant=grant)
            )
        assert exc.value.refusal is EnumMcpServerRefusal.TOOL_NOT_LISTED
        messages.add(str(exc.value).replace(repr(tool), "<tool>"))
    assert len(messages) == 1


@pytest.mark.unit
def test_an_unreadable_registry_is_not_a_missing_tool() -> None:
    with pytest.raises(McpServerRefusalError) as exc:
        _admit("send", GRANT_A, rows=RuntimeError("db down"))
    assert exc.value.refusal is EnumMcpServerRefusal.REGISTRY_UNREADABLE
