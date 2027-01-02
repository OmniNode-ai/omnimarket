# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plugin tree installer's branch_hold_hours is a declared setting, a positive number only (OMN-27515).

Exemplar followed: node_overlay_setting_set/test_setting_set_c29_spend_limit_omn27955.py (the handler over the loopback store).
"""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_plugin_tree_install_effect"
KEY = "branch_hold_hours"


def _request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": value, "actor": ACTOR}
    )


# Arbitrary fixture numbers, not a stored limit.
@pytest.mark.parametrize("value", [7, 2.5])
async def test_branch_hold_hours_positive_number_is_stored(value: float) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_request(value))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == OVERLAY
    assert record["document"] == {KEY: value}


@pytest.mark.parametrize(
    "value",
    [0, -1, -0.5, "7", True, None, float("inf"), float("nan"), [7], {"hours": 7}],
)
async def test_branch_hold_hours_refuses_anything_else(value: object) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises((SettingValueInvalidError, ValidationError)):
        await handler.handle(_request(value))
    assert bus.published == []
