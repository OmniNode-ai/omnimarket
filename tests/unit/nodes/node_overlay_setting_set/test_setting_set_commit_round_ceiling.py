# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ceiling on commit check rounds of a lab job is a declared setting, validated by its model (OMN-28393)."""

from __future__ import annotations

import json

import pytest

from omnimarket.models.overlay_documents.model_lane_commit_rounds_overlay import (
    LANE_COMMIT_ROUNDS_OVERLAY_ID,
    ModelLaneCommitRoundsOverlay,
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
            "overlay_id": LANE_COMMIT_ROUNDS_OVERLAY_ID,
            "key": "round_ceiling",
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_commit_round_ceiling_reads_back_through_the_model() -> None:
    handler, bus, _ = build(live={})
    # A made-up fixture number, not the stored ceiling.
    result = await handler.handle(req(7))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelLaneCommitRoundsOverlay.model_validate(record["document"])
    assert loaded.round_ceiling == 7


@pytest.mark.parametrize("value", [0, -1, 2.5, "3", True])
async def test_commit_round_ceiling_refuses_a_value_the_model_refuses(
    value: object,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(value))
    assert bus.published == []
