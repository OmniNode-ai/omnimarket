# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The MCP server's allow list is read from the settings store over the contract default (OMN-26846)."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

import pytest

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.overlay_source_store import (
    OVERLAY_ID,
    StoreAllowListSource,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpGrant,
    ModelMcpRegistryRow,
    ModelMcpToolCallRequest,
    ModelMcpToolEntry,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)


def _tool(name: str) -> ModelMcpToolEntry:
    return ModelMcpToolEntry(
        tool_name=name,
        description=name,
        timeout_seconds=30,
        input_model=f"pkg.{name}In",
        output_model=f"pkg.{name}Out",
        command_topic=f"onex.cmd.t.{name}.v1",
        completed_topic=f"onex.evt.t.{name}-done.v1",
        failed_topic=f"onex.evt.t.{name}-failed.v1",
    )


class _Reader:
    def read_registrations(self) -> Sequence[ModelMcpRegistryRow]:
        return [
            ModelMcpRegistryRow(
                node_name="n",
                state=EnumMcpRegistrationState.ACTIVE,
                expose=True,
                tools=(_tool("delegate"), _tool("cognee_recall"), _tool("other")),
            )
        ]


def _put(store: InMemoryOverlayStore, document: Mapping[str, object] | None) -> None:
    record: dict[str, object] = {
        "overlay_id": OVERLAY_ID,
        "loaded_at": datetime.now(UTC).isoformat(),
    }
    if document is not None:
        record["document"] = document
    asyncio.run(store.write_version(record))  # type: ignore[arg-type]


def _handler(store: object) -> HandlerMcpToolsList:
    return HandlerMcpToolsList(_Reader(), StoreAllowListSource(lambda: store))  # type: ignore[arg-type, return-value]


def _names(
    handler: HandlerMcpToolsList, grant: ModelMcpGrant | None = None
) -> list[str]:
    return sorted(
        t.tool_name for t in handler.handle(ModelMcpToolsListRequest(grant=grant)).tools
    )


class _Unreachable:
    async def read_current(self, overlay_id: str) -> None:
        raise ConnectionError("store down")


@pytest.mark.unit
def test_store_value_with_grant_lists_exactly_those_two() -> None:
    store = InMemoryOverlayStore()
    _put(store, {"allowed_tools": ["delegate", "cognee_recall"]})
    grant = ModelMcpGrant(tool_names=frozenset({"delegate", "cognee_recall"}))
    assert _names(_handler(store), grant) == ["cognee_recall", "delegate"]


@pytest.mark.unit
def test_no_store_value_lists_exactly_the_contract_default() -> None:
    assert _names(_handler(InMemoryOverlayStore())) == ["delegate"]


@pytest.mark.unit
def test_store_record_without_the_key_lists_the_contract_default() -> None:
    store = InMemoryOverlayStore()
    _put(store, {"something_else": 1})
    assert _names(_handler(store)) == ["delegate"]


@pytest.mark.unit
def test_unreachable_store_refuses_listing_by_name() -> None:
    with pytest.raises(McpServerRefusalError) as raised:
        _names(_handler(_Unreachable()))
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
def test_unreachable_store_refuses_admission_by_name() -> None:
    admission = HandlerMcpToolCallAdmission(_handler(_Unreachable()))
    with pytest.raises(McpServerRefusalError) as raised:
        admission.handle(ModelMcpToolCallRequest(tool_name="delegate"))
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
def test_store_factory_that_fails_refuses_by_name() -> None:
    def boom() -> object:
        raise RuntimeError("no store kind")

    handler = HandlerMcpToolsList(_Reader(), StoreAllowListSource(boom))  # type: ignore[arg-type]
    with pytest.raises(McpServerRefusalError) as raised:
        handler.handle(ModelMcpToolsListRequest())
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
@pytest.mark.parametrize(
    "document",
    [
        {"allowed_tools": "delegate"},
        {"allowed_tools": [1]},
        {"allowed_tools": [""]},
        None,
    ],
)
def test_malformed_record_refuses_never_defaults(document: object) -> None:
    store = InMemoryOverlayStore()
    _put(store, document)  # type: ignore[arg-type]
    with pytest.raises(McpServerRefusalError) as raised:
        _names(_handler(store))
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
def test_tool_removed_from_store_is_refused_on_the_next_call_without_restart() -> None:
    store = InMemoryOverlayStore()
    _put(store, {"allowed_tools": ["delegate", "cognee_recall"]})
    admission = HandlerMcpToolCallAdmission(_handler(store))
    request = ModelMcpToolCallRequest(tool_name="cognee_recall")
    assert admission.handle(request).route.tool_name == "cognee_recall"
    _put(store, {"allowed_tools": ["delegate"]})
    with pytest.raises(McpServerRefusalError) as raised:
        admission.handle(request)
    assert raised.value.refusal is EnumMcpServerRefusal.TOOL_NOT_LISTED


@pytest.mark.unit
def test_a_set_value_reaches_the_next_listing() -> None:
    store = InMemoryOverlayStore()
    handler = _handler(store)
    assert _names(handler) == ["delegate"]
    _put(store, {"allowed_tools": ["delegate", "other"]})
    assert _names(handler) == ["delegate", "other"]


@pytest.mark.unit
def test_reads_inside_a_running_event_loop() -> None:
    store = InMemoryOverlayStore()
    _put(store, {"allowed_tools": ["other"]})
    handler = _handler(store)

    async def inside() -> list[str]:
        return _names(handler)

    assert asyncio.run(inside()) == ["other"]
