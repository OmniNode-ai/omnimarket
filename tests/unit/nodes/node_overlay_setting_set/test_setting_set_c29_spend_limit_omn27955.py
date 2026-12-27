# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The c29 check's monthly spend limit is a declared setting, validated by its model (OMN-27955)."""

from __future__ import annotations

import json

import pytest

from omnimarket.models.overlay_documents.model_c29_customer_byo_key_check_overlay import (
    C29_CUSTOMER_BYO_KEY_CHECK_OVERLAY_ID,
    ModelC29CustomerByoKeyCheckOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit


def req(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": C29_CUSTOMER_BYO_KEY_CHECK_OVERLAY_ID,
            "key": "monthly_spend_limit_usd",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_c29_spend_limit_reads_back_through_the_model() -> None:
    handler, bus, _ = build(live={})
    # An arbitrary fixture number, not the stored limit.
    result = await handler.handle(req(7.5))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelC29CustomerByoKeyCheckOverlay.model_validate(record["document"])
    assert loaded.monthly_spend_limit_usd == 7.5


@pytest.mark.parametrize("value", [0, -1.0, "7.5", True])
async def test_c29_spend_limit_refuses_a_value_the_model_refuses(value: object) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []
