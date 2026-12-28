# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The own-model check's expected machine and model are set in the store, each through its own model (OMN-28111)."""

from __future__ import annotations

import json

import pytest

from omnimarket.models.overlay_documents.model_own_model_check_overlay import (
    OWN_MODEL_CHECK_OVERLAY_ID,
    ModelOwnModelCheckOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": OWN_MODEL_CHECK_OVERLAY_ID,
            "key": key,
            "value": value,
            "actor": ACTOR,
        }
    )


async def test_own_model_target_from_store_machine_and_model_read_back_through_the_model() -> (
    None
):
    handler, bus, _ = build(live={})
    await handler.handle(req("machine_id", "example-machine"))
    result = await handler.handle(req("model", "example-model-1"))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    loaded = ModelOwnModelCheckOverlay.model_validate(record["document"])
    assert loaded.machine_id == "example-machine"
    assert loaded.model == "example-model-1"


@pytest.mark.parametrize(
    ("key", "value"),
    [("machine_id", "has a space"), ("model", "../not a model"), ("model", "")],
)
async def test_own_model_target_from_store_refuses_a_value_the_model_refuses(
    key: str, value: str
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(key, value))
    assert bus.published == []
