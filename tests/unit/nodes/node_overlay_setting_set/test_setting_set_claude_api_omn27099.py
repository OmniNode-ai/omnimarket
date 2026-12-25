# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Claude API backends are a declared store setting: ``claude_api`` on the delegation routing overlay (OMN-27099).

The ordered key slots carry store key NAMES and workspace ids; a key value is refused at the overlay model.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY_ID = "delegation_routing"
KEY = "claude_api"


def section(key_ref: str = "llm.anthropic.api_key_1") -> dict[str, JsonValue]:
    return {
        "backends": [
            {
                "backend_id": "claude-api-fable",
                "model_name": "claude-fable-5-2",
                "endpoint_url": "https://api.anthropic.com/v1/messages",
                "tier": "frontier_api",
                "timeout_ms": 600000,
                "max_tokens": 64000,
                "capabilities": ["reasoning"],
                "keys": [{"key_ref": key_ref, "workspace_id": "wrkspc_one"}],
            }
        ]
    }


def req(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_claude_api_setting() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert KEY in keys
    assert "claude_api.backends.{backend}.keys" in keys


async def test_the_claude_api_section_is_set_when_the_store_holds_no_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(section()))
    assert result.setting_path == "claude_api"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"]["schema_version"] == "delegation_routing_overlay.v1"
    assert row["document"]["claude_api"] == section()


async def test_a_key_value_in_place_of_a_name_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(section(key_ref="sk-ant-api03-notaname")))
    assert bus.published == []


async def test_one_backends_key_slots_are_set_by_backend_id() -> None:
    from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
    from tests.unit.nodes.node_overlay_setting_set.support import LIVE_LOADED_AT

    document = {
        "schema_version": "delegation_routing_overlay.v1",
        "claude_api": section(),
    }
    live = {
        OVERLAY_ID: ModelOverlayStoreRecord(
            overlay_id=OVERLAY_ID,
            digest=document_digest(document),
            document=document,
            source_ref=f"{OVERLAY_ID}@abc123",
            loaded_by="loader",
            loaded_at=LIVE_LOADED_AT,
        ).model_dump(mode="json")
    }
    handler, bus, _ = build(live)
    slots = [
        {"key_ref": "llm.anthropic.api_key_1", "workspace_id": "wrkspc_one"},
        {"key_ref": "llm.anthropic.api_key_2", "workspace_id": "wrkspc_two"},
    ]
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {
                "overlay_id": OVERLAY_ID,
                "key": "claude_api.backends.claude-api-fable.keys",
                "value": slots,
                "actor": ACTOR,
            }
        )
    )
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"]["claude_api"]["backends"][0]["keys"] == slots
