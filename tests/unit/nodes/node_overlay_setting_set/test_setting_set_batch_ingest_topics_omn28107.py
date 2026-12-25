# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The batch ingest door's topic allowlist is a declared setting of its own (OMN-28107)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    build,
    contract,
    live_record,
)

pytestmark = pytest.mark.unit

DOOR = "node_gateway_batch_ingest_effect"
EXAMPLE = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_gateway_batch_ingest_effect/overlay.example.yaml"
    ).read_text(encoding="utf-8")
)


def stored(document: dict[str, JsonValue]) -> dict[str, dict[str, object]]:
    record = live_record(document, source_ref=f"{DOOR}@abc123")
    return {DOOR: {**record, "overlay_id": DOOR}}


def req(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": DOOR, "key": "topics", "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_door_topics() -> None:
    rows = {(r["overlay_id"], r["key"]) for r in contract()["settable_settings"]}
    assert (DOOR, "topics") in rows


async def test_the_topic_list_is_set_and_the_rest_of_the_record_is_kept() -> None:
    live = {**EXAMPLE, "topics": EXAMPLE["topics"][:1]}
    handler, bus, _ = build(live=stored(live))
    result = await handler.handle(req(EXAMPLE["topics"]))
    ((_, raw),) = bus.on(result.loaded_topic)
    document = json.loads(raw)["document"]
    assert document["topics"] == EXAMPLE["topics"]
    assert document["tenants"] == EXAMPLE["tenants"]
    assert document["claims"] == EXAMPLE["claims"]


async def test_a_topic_that_carries_a_tenant_prefix_is_refused() -> None:
    handler, bus, _ = build(live=stored(EXAMPLE))
    bad = [{"topic": "tenant-b.onex.evt.x.v1", "topic_max_message_bytes": 4096}]
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(bad))
    assert bus.published == []
