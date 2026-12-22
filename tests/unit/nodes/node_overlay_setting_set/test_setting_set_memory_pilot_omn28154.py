# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The memory pilot's set location and frozen digest are set in the store (OMN-28154)."""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_memory_pilot_effect.models.model_memory_pilot import (
    ModelMemoryPilotOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_memory_pilot_effect"
DOCUMENT: dict[str, JsonValue] = {
    "backend": "in_memory",
    "frozen_hash": "a" * 64,
    "pilot_dir": "/example/old-set",
    "telemetry_disabled": True,
    "allowed_hosts": ["127.0.0.1"],
}


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_first_record_then_the_set_path_and_digest_read_back() -> None:
    handler, bus, _ = build(live={})
    await handler.handle(req("overlay", DOCUMENT))
    await handler.handle(req("pilot_dir", "/example/new-set"))
    result = await handler.handle(req("frozen_hash", "b" * 64))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelMemoryPilotOverlay.model_validate(record["document"])
    assert str(loaded.pilot_dir) == "/example/new-set"
    assert loaded.frozen_hash == "b" * 64
    assert loaded.allowed_hosts == ("127.0.0.1",)


@pytest.mark.parametrize(
    ("key", "value"), [("frozen_hash", "not-a-digest"), ("pilot_dir", 7)]
)
async def test_a_value_the_pilot_model_refuses_publishes_nothing(
    key: str, value: JsonValue
) -> None:
    handler, bus, _ = build(live={})
    await handler.handle(req("overlay", DOCUMENT))
    published = len(bus.published)
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(key, value))
    assert len(bus.published) == published
