# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The bound of the runtime's shutdown drain is a declared setting of the settings store (OMN-27109).

The runtime reads the record ``runtime_shutdown_drain`` at boot and raises on one its model refuses, so the setter
must refuse every document that model refuses. Exemplar followed: test_setting_set_c29_spend_limit_omn27955.py.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlaySettingSetRefusedError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

# The record name and field the runtime reads (omnibase_infra ModelShutdownDrainSetting).
OVERLAY_ID = "runtime_shutdown_drain"
KEY = "drain_seconds"


def req(value: object, key: str = KEY) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


# Arbitrary fixture numbers and the two ends of the range the reader accepts, not the stored bound.
@pytest.mark.parametrize("value", [0, 17, 42.5, 300])
async def test_the_first_set_creates_the_record_the_runtime_reads(
    value: float,
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(value))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == OVERLAY_ID
    assert record["document"] == {KEY: value}


@pytest.mark.parametrize("value", [-1, 300.5, 3600, "42", True, None, {}])
async def test_a_value_the_runtime_would_refuse_at_boot_is_refused(
    value: object,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []


async def test_another_key_of_the_record_is_not_declared() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(OverlaySettingSetRefusedError):
        await handler.handle(req(17, key="other_seconds"))
    assert bus.published == []
