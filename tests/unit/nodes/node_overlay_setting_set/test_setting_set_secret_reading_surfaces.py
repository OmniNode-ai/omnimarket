# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The secret reading's surface lists are declared settable store settings."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_secret_reading_effect.secret_reading_support import document
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, live_record

pytestmark = pytest.mark.unit

OVERLAY = "node_secret_reading_effect"


def live() -> dict[str, object]:
    record = live_record(
        document=document(), source_ref="node_secret_reading_effect@test"
    )
    record["overlay_id"] = OVERLAY
    return {OVERLAY: record}


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


@pytest.mark.parametrize("key", ["exposure.surfaces", "exposure.optional_surfaces"])
async def test_each_surface_list_is_declared_and_settable(key: str) -> None:
    handler, bus, _ = build(live=live())
    result = await handler.handle(req(key, ["/example/a/*.log"]))
    assert bus.on(result.loaded_topic)


async def test_a_surface_list_that_is_not_a_list_of_strings_is_refused() -> None:
    handler, bus, _ = build(live=live())
    with pytest.raises((SettingValueInvalidError, SettingNotDeclaredError)):
        await handler.handle(req("exposure.surfaces", "one-string"))
    assert bus.published == []
