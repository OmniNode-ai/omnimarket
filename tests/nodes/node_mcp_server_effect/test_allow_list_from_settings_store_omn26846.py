# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The MCP server's allow list is read from the settings store over the contract default (OMN-26846)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from importlib.resources import files
from typing import Any

import pytest
import yaml
from omnibase_core.enums.enum_mcp_tool_access_class import EnumMcpToolAccessClass

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_documents.model_mcp_server_overlay import (
    ModelMcpServerOverlay,
)
from omnimarket.nodes.node_mcp_server_effect.handlers import overlay_source_store
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tool_call_admission import (
    HandlerMcpToolCallAdmission,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.handlers.overlay_source_store import (
    ALLOWED_TOOLS_KEY,
    OVERLAY_ID,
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
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

Use = Callable[[object], HandlerMcpToolsList]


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
        access_class=EnumMcpToolAccessClass.READ,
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


@pytest.fixture
def use(settings_store: dict[str, Any]) -> Callable[[object], HandlerMcpToolsList]:
    """Point the node's settings store at ``store`` and build the handler as the runtime does."""

    def build_handler(store: object) -> HandlerMcpToolsList:
        settings_store["store"] = store
        return HandlerMcpToolsList(_Reader())

    return build_handler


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
def test_store_value_with_grant_lists_exactly_those_two(use: Use) -> None:
    store = InMemoryOverlayStore()
    _put(store, {"allowed_tools": ["delegate", "cognee_recall"]})
    grant = ModelMcpGrant(tool_names=frozenset({"delegate", "cognee_recall"}))
    assert _names(use(store), grant) == ["cognee_recall", "delegate"]


@pytest.mark.unit
def test_no_store_value_lists_exactly_the_contract_default(use: Use) -> None:
    assert _names(use(InMemoryOverlayStore())) == ["delegate"]


@pytest.mark.unit
def test_store_record_without_the_key_lists_the_contract_default(use: Use) -> None:
    store = InMemoryOverlayStore()
    _put(store, {"something_else": 1})
    assert _names(use(store)) == ["delegate"]


@pytest.mark.unit
def test_unreachable_store_refuses_listing_by_name(use: Use) -> None:
    with pytest.raises(McpServerRefusalError) as raised:
        _names(use(_Unreachable()))
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
def test_unreachable_store_refuses_admission_by_name(use: Use) -> None:
    admission = HandlerMcpToolCallAdmission(use(_Unreachable()))
    with pytest.raises(McpServerRefusalError) as raised:
        admission.handle(ModelMcpToolCallRequest(tool_name="delegate"))
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
def test_store_factory_that_fails_refuses_by_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("no store kind")

    monkeypatch.setattr(overlay_source_store, "build_overlay_store", boom)
    handler = HandlerMcpToolsList(_Reader())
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
def test_malformed_record_refuses_never_defaults(document: object, use: Use) -> None:
    store = InMemoryOverlayStore()
    _put(store, document)  # type: ignore[arg-type]
    with pytest.raises(McpServerRefusalError) as raised:
        _names(use(store))
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


@pytest.mark.unit
def test_tool_removed_from_store_is_refused_on_the_next_call_without_restart(
    use: Use,
) -> None:
    store = InMemoryOverlayStore()
    _put(store, {"allowed_tools": ["delegate", "cognee_recall"]})
    admission = HandlerMcpToolCallAdmission(use(store))
    request = ModelMcpToolCallRequest(tool_name="cognee_recall")
    assert admission.handle(request).route.tool_name == "cognee_recall"
    _put(store, {"allowed_tools": ["delegate"]})
    with pytest.raises(McpServerRefusalError) as raised:
        admission.handle(request)
    assert raised.value.refusal is EnumMcpServerRefusal.TOOL_NOT_LISTED


@pytest.mark.unit
def test_a_set_value_reaches_the_next_listing(use: Use) -> None:
    store = InMemoryOverlayStore()
    handler = use(store)
    assert _names(handler) == ["delegate"]
    _put(store, {"allowed_tools": ["delegate", "other"]})
    assert _names(handler) == ["delegate", "other"]


@pytest.mark.unit
def test_reads_inside_a_running_event_loop(use: Use) -> None:
    store = InMemoryOverlayStore()
    _put(store, {"allowed_tools": ["other"]})
    handler = use(store)

    async def inside() -> list[str]:
        return _names(handler)

    assert asyncio.run(inside()) == ["other"]


@pytest.mark.unit
def test_the_set_command_declares_the_allow_list() -> None:
    """The set command refuses an undeclared key, so AC3's set step needs this declaration."""
    contract = yaml.safe_load(
        files("omnimarket.nodes.node_overlay_setting_set_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    (spec,) = [
        s for s in load_settable_settings(contract) if s.overlay_id == OVERLAY_ID
    ]
    assert spec.resolve(ALLOWED_TOOLS_KEY) == ALLOWED_TOOLS_KEY
    assert spec.first_document == {}
    ModelMcpServerOverlay.model_validate({"allowed_tools": ["delegate"]})


@pytest.mark.unit
async def test_a_value_the_set_command_writes_reaches_the_next_listing(
    use: Use,
) -> None:
    """The real set handler builds the write; the record it commits is what the next listing reads."""
    handler, _, loop = build({})
    listing = use(loop)
    assert _names(listing) == ["delegate"]
    await handler.handle(
        ModelOverlaySettingSetRequest(
            overlay_id=OVERLAY_ID,
            key=ALLOWED_TOOLS_KEY,
            value=["delegate", "other"],
            actor=ACTOR,
        )
    )
    assert _names(listing) == ["delegate", "other"]
