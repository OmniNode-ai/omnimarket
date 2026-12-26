# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A set on the delegation-health overlay's required_local_model key creates its first record on an empty store."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_delegation_health_compute import (
    runtime_local_rung_ruling_tick as tick,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    NOW,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_delegation_health_compute"
KEY = "required_local_model"
MODEL = "Qwen4-35B-A3B"
DOC_MODEL = "omnimarket.models.overlay_documents.model_delegation_health_overlay:ModelDelegationHealthOverlay"


def req(overlay: str, key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
    )


def test_contract_declares_the_row() -> None:
    """The overlay contract declares the required_local_model key and the model failure share keys."""
    rows = [
        (row["key"], row["path"], row["document_model"])
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert rows == [
        (key, key, DOC_MODEL)
        for key in (
            KEY,
            "model_failure_share_percent",
            "model_failure_min_attempts",
            "model_failure_window_minutes",
            "model_failure_row_limit",
        )
    ]


async def test_a_set_value_is_read_back_by_read_ruled_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The document the set stores is the one read_ruled_model reads the model from."""
    handler, bus, _ = build(live={})
    result = await handler.handle(req(OVERLAY_ID, KEY, MODEL))
    ((_, record_raw),) = bus.on(result.loaded_topic)
    document = json.loads(record_raw)["document"]
    seen: list[str] = []

    def fake_read(overlay_id: str) -> SimpleNamespace:
        seen.append(overlay_id)
        return SimpleNamespace(document=document)

    monkeypatch.setattr(tick, "read_overlay", fake_read)
    assert tick.read_ruled_model() == MODEL
    assert seen == [tick.RULED_MODEL_OVERLAY_ID]


async def test_set_on_empty_store_is_accepted_and_stored() -> None:
    """Setting required_local_model on an empty store creates the first record."""
    handler, bus, _ = build(live={})
    result = await handler.handle(req(OVERLAY_ID, KEY, MODEL))
    assert result.previous_present is False
    assert result.set_at == NOW
    ((_, record_raw),) = bus.on(result.loaded_topic)
    record = json.loads(record_raw)
    assert record["document"] == {"schema_version": 1, "required_local_model": MODEL}
    assert record["loaded_by"] == ACTOR
    assert record["operator_paths"] == [KEY]
    assert len(bus.on(result.audit_topic)) == 1


@pytest.mark.parametrize("bad_value", ["", "   ", 42, None, True])
async def test_blank_or_non_string_values_raise_and_publish_nothing(
    bad_value: object,
) -> None:
    """Blank or non-string values for required_local_model are refused; nothing is published."""
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(OVERLAY_ID, KEY, bad_value))
    assert bus.published == []


async def test_undeclared_key_raises_setting_not_declared() -> None:
    """A key not declared on the overlay raises SettingNotDeclaredError."""
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req(OVERLAY_ID, "not_a_real_key", "anything"))
    assert bus.published == []
