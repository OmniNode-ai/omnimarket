# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The idle listener's restart bound is a declared setting of the settings store (OMN-19355).

A number set through the setter's handler is read back by omnibase_infra's ``ModelConsumerIdleBoundSetting``, the
model the event bus reads the record with. A value that model would refuse is refused with nothing written.
"""

from __future__ import annotations

import json

import pytest
from omnibase_infra.models.event_bus.model_consumer_idle_bound_setting import (
    ModelConsumerIdleBoundSetting,
)

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlaySettingSetRefusedError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY_ID = ModelConsumerIdleBoundSetting.overlay_id
KEY = "idle_seconds"


def req(value: object, key: str = KEY) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


# Arbitrary fixture numbers, not the stored bound.
@pytest.mark.parametrize("value", [0.5, 17, 42.5])
async def test_consumer_idle_bound_set_is_read_back_by_the_bus_model(
    value: float,
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(value))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == OVERLAY_ID
    read = ModelConsumerIdleBoundSetting.model_validate(record["document"])
    assert read.idle_seconds == value


@pytest.mark.parametrize(
    "value",
    [0, -1, -0.5, float("inf"), float("nan"), "42", True, None, {}, [17]],
)
async def test_consumer_idle_bound_refuses_a_bad_value_and_writes_nothing(
    value: object,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []


async def test_consumer_idle_bound_declares_no_other_key() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(OverlaySettingSetRefusedError):
        await handler.handle(req(17, key="other_seconds"))
    assert bus.published == []
