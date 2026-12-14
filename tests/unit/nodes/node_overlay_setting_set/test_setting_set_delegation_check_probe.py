# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check probe's settings are set in the store: the whole document first, then the fall-through leg (OMN-26043)."""

from __future__ import annotations

import json

import pytest

from omnimarket.models.overlay_documents.model_delegation_check_probe_overlay import (
    ModelDelegationCheckProbeOverlay,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.handler_delegation_check_probe import (
    contract_topics,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_delegation_check_probe_effect"
PROBE = {
    "checks": ["C13", "C14"],
    "history_file": "runs.jsonl",
    "history_keep": 5,
    "result_topic": contract_topics()[0],
    "responder_timeout_s": 10,
}
FALL_THROUGH = {
    "checks": ["C13", "C14"],
    "secret_ref": "llm.example.api_key",
    "key_env": "EXAMPLE_FALLTHROUGH_KEY",
    "model": "example/model-id",
}


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_fall_through_on_an_empty_store_is_refused_until_the_document_is_set() -> (
    None
):
    handler, bus, _ = build(live={})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(req("fall_through", FALL_THROUGH))
    assert bus.published == []


async def test_fall_through_set_on_the_probe_document_reads_back_through_its_model() -> (
    None
):
    handler, bus, _ = build(live={})
    await handler.handle(req("probe", PROBE))
    result = await handler.handle(req("fall_through", FALL_THROUGH))
    assert result.previous_present is False
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == {**PROBE, "fall_through": FALL_THROUGH}
    assert "fall_through" in record["operator_paths"]
    loaded = ModelDelegationCheckProbeOverlay.model_validate(record["document"])
    assert loaded.fall_through is not None
    assert loaded.fall_through.model == FALL_THROUGH["model"]


async def test_a_fall_through_the_model_refuses_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    await handler.handle(req("probe", PROBE))
    before = len(bus.published)
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            req("fall_through", {**FALL_THROUGH, "secret_ref": "not a reference"})
        )
    assert len(bus.published) == before
