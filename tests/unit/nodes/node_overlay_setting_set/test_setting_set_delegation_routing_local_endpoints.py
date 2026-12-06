# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``delegation_routing`` ``local_endpoints.backends`` is a declared setting: a routing change is a store write, never a pull request.

The value is validated against the whole routing overlay model, the model the overlay loader validates the file with, so the
per-backend ``endpoint_url``, ``model_name`` and ``placement`` fields are refused or accepted exactly as the loader would.
"""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "delegation_routing"
KEY = "local_endpoints.backends"
PATH = "local_endpoints/backends"
MODEL = "omnimarket.models.delegation.model_delegation_routing_overlay:ModelDelegationRoutingOverlay"


def routing_record() -> dict[str, Any]:
    document: dict[str, JsonValue] = {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": {
            "backends": [
                {
                    "backend_id": "local-coder",
                    "provider": "local",
                    "tier": "local",
                    "endpoint_url": "http://gpu-a.invalid:8000/v1/chat/completions",
                    "model_name": "old-model",
                }
            ]
        },
    }
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def backend(**over: JsonValue) -> dict[str, JsonValue]:
    row: dict[str, JsonValue] = {
        "backend_id": "local-coder",
        "provider": "local",
        "tier": "local",
        "endpoint_url": "http://gpu-b.invalid:8000/v1/chat/completions",
        "model_name": "qwen4-35b-a3b",
    }
    row.update(over)
    return row


def request(value: JsonValue, key: str = KEY) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_local_endpoints_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        (KEY, PATH, MODEL)
    ]
    assert rows[0]["loader_asserted"] is False


async def test_a_backend_list_is_written_and_read_back_from_the_scratch_store() -> None:
    handler, _bus, loop = build({OVERLAY_ID: routing_record()})
    placement: dict[str, JsonValue] = {
        "tier": "local",
        "fallback_for": ["local-coder"],
        "max_context_tokens": 32768,
        "mode": "spread",
    }
    value: JsonValue = [backend(), backend(backend_id="local-b", placement=placement)]
    result = await handler.handle(request(value))
    assert result.setting_path == PATH
    await loop.refresh()
    stored = await loop.read_current(OVERLAY_ID)
    assert stored is not None
    assert stored["document"]["local_endpoints"]["backends"] == value
    assert stored["document"]["schema_version"] == "delegation_routing_overlay.v1"
    assert stored["operator_paths"] == [PATH]


@pytest.mark.parametrize(
    ("value", "field"),
    [
        ([backend(endpoint_url="")], "backends"),
        ([backend(model_name="")], "backends"),
        ([backend(explicit_pin_only=True)], "backends"),
        ([backend(api_key_env="KEY")], "backends"),
        ([backend(), backend()], "backends"),
        ([backend(placement={"tier": "local"})], "backends"),
        ([], "backends"),
        ("http://x", "backends"),
        (None, "backends"),
    ],
)
async def test_an_invalid_backend_list_is_refused_and_nothing_is_written(
    value: JsonValue, field: str
) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingValueInvalidError, match=field):
        await handler.handle(request(value))
    assert bus.published == []


@pytest.mark.parametrize("key", ["local_endpoints", "harness_backends", "nope"])
async def test_a_neighbouring_key_is_still_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request([], key=key))
    assert bus.published == []
