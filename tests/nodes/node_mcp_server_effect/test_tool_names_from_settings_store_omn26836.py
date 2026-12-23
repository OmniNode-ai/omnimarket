# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The server's allow list is the settings store's record when one exists (OMN-26836).

The handler is built as the runtime builds it (no store argument); the declared store is
replaced by an in-memory one, so the read goes through the production reader path.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_mcp_server_effect.handlers.handler_mcp_tools_list import (
    HandlerMcpToolsList,
)
from omnimarket.nodes.node_mcp_server_effect.models.model_mcp_tools_list import (
    ModelMcpGrant,
    ModelMcpRegistryRow,
    ModelMcpToolsListRequest,
)
from omnimarket.nodes.node_mcp_server_effect.models.refusal import (
    EnumMcpServerRefusal,
    McpServerRefusalError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_mcp_server_effect.test_contract_wiring import _Reader, _tool
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_mcp_server_effect"
NAMES = [
    "delegate",
    "cognee_recall",
    "cognee_cognify_status",
    "cognee_remember",
    "cognee_forget",
]


def _handler() -> HandlerMcpToolsList:
    row = ModelMcpRegistryRow(
        node_name="n",
        state="active",
        expose=True,
        tools=tuple(_tool(name) for name in [*NAMES, "not_allowed"]),
    )
    return HandlerMcpToolsList(_Reader([row]))


def _listed(handler: HandlerMcpToolsList) -> set[str]:
    grant = ModelMcpGrant(tool_names=frozenset([*NAMES, "not_allowed"]))
    result = handler.handle(ModelMcpToolsListRequest(grant=grant))
    return {tool.tool_name for tool in result.tools}


def _declare(monkeypatch: pytest.MonkeyPatch, store: object) -> None:
    monkeypatch.setattr(
        declared_source, "resolve_declared_overlay_store", lambda *_a, **_k: store
    )


async def _store_holding(document: dict[str, Any]) -> InMemoryOverlayStore:
    store = InMemoryOverlayStore()
    record = ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY}@test",
        loaded_by="test",
        loaded_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    await store.write_version(record.model_dump(mode="json"))
    return store


async def test_the_reader_returns_the_stored_allow_list_not_the_contract_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, await _store_holding({"allowed_tools": NAMES}))
    assert _listed(_handler()) == set(NAMES)


async def test_a_store_with_no_record_leaves_the_contract_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, InMemoryOverlayStore())
    assert _listed(_handler()) == {"delegate"}


class _DeadStore:
    async def read_current(self, overlay_id: str) -> None:
        raise ConnectionError("down")


def test_a_store_that_does_not_answer_is_a_named_refusal_not_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _declare(monkeypatch, _DeadStore())
    with pytest.raises(McpServerRefusalError) as raised:
        _listed(_handler())
    assert raised.value.refusal is EnumMcpServerRefusal.SETTINGS_UNREADABLE


async def test_a_set_creates_the_record_the_server_then_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    setter, bus, _ = build({})
    await setter.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": OVERLAY,
                "key": "allowed_tools",
                "value": NAMES,
                "actor": ACTOR,
            }
        )
    )
    written = next(
        row
        for row in (json.loads(v) for _topic, _key, v in bus.published)
        if row.get("overlay_id") == OVERLAY
    )
    _declare(monkeypatch, await _store_holding(written["document"]))
    assert _listed(_handler()) == set(NAMES)
