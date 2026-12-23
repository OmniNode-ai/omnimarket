# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegate node's contract exposes the ``delegate`` MCP tool (OMN-15920).

The one MCP server lists the tools that registered node contracts declare in an
``mcp`` block (``expose`` plus a ``tools`` list). This pins the delegate node's block
to the shape the tools/list handler reads: the entry validates, its models resolve,
and its topics are the ones the same contract already routes the command and the
terminal events on.
"""

from __future__ import annotations

import importlib
import importlib.resources
from typing import Any

import pytest
import yaml

from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.nodes.node_mcp_server_effect.handlers import overlay_source_store
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    EnumMcpRegistrationState,
    ModelMcpGrant,
    ModelMcpRegistryRow,
    ModelMcpToolEntry,
    ModelMcpToolsListRequest,
)

PACKAGE = "omnimarket.nodes.node_delegate_skill_orchestrator"
NODE_NAME = "node_delegate_skill_orchestrator"


def _contract() -> dict[str, Any]:
    loaded = yaml.safe_load(
        importlib.resources.files(PACKAGE).joinpath("contract.yaml").read_text()
    )
    assert isinstance(loaded, dict)
    return loaded


def _resolve(dotted: str) -> object:
    module_path, _, class_name = dotted.rpartition(".")
    return getattr(importlib.import_module(module_path), class_name)


def _entries() -> list[ModelMcpToolEntry]:
    mcp = _contract()["mcp"]
    # The registry entry mirrors the fields the server reads, the contract's own access class included.
    return [ModelMcpToolEntry.model_validate(raw) for raw in mcp["tools"]]


def test_delegate_tool_declares_an_access_class() -> None:
    """Every MCP tool entry carries a read, write or destructive access class; a delegation records a result."""
    classes = [raw["access_class"] for raw in _contract()["mcp"]["tools"]]
    assert classes == ["write"]


def test_contract_exposes_exactly_the_delegate_tool() -> None:
    mcp = _contract()["mcp"]
    assert mcp["expose"] is True
    assert "tool_name" not in mcp, "old single-tool mcp block"
    assert [entry.tool_name for entry in _entries()] == ["delegate"]


def test_delegate_entry_models_resolve_to_the_contract_models() -> None:
    contract = _contract()
    entry = _entries()[0]
    assert entry.input_model == (
        f"{contract['input_model']['module']}.{contract['input_model']['class']}"
    )
    assert _resolve(entry.input_model).__name__ == "ModelDelegateSkillRequest"
    assert _resolve(entry.output_model).__name__ == "ModelDelegateSkillResponse"


def test_delegate_entry_topics_are_the_ones_the_contract_routes() -> None:
    contract = _contract()
    entry = _entries()[0]
    assert entry.command_topic == contract["runtime_dispatch"]["command_topic"]
    published = {item["topic"] for item in contract["published_events"]}
    assert entry.completed_topic in published
    assert entry.failed_topic in published
    assert entry.completed_topic == contract["terminal_event"]
    assert entry.completed_topic != entry.failed_topic


def test_tools_list_lists_delegate_from_the_contract_entry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The store answers and holds no allow list, so the server's contract default applies.
    store = InMemoryOverlayStore()
    monkeypatch.setattr(
        overlay_source_store, "build_overlay_store", lambda *_a, **_k: store
    )

    class _Reader:
        def read_registrations(self) -> list[ModelMcpRegistryRow]:
            return [
                ModelMcpRegistryRow(
                    node_name=NODE_NAME,
                    state=EnumMcpRegistrationState.ACTIVE,
                    expose=True,
                    tools=tuple(_entries()),
                )
            ]

    # delegate is a write tool: it is listed only to a caller whose grant names it.
    result = HandlerMcpToolsList(_Reader()).handle(
        ModelMcpToolsListRequest(
            grant=ModelMcpGrant(tool_names=frozenset({"delegate"}))
        )
    )
    assert [(t.tool_name, t.node_name) for t in result.tools] == [
        ("delegate", NODE_NAME)
    ]
