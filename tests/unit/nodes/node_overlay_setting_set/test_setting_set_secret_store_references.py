# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""secret_store.references is set in the store as a map of alias to an /shared/env path, and a path only (OMN-20266)."""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_secret_store_effect"
KEY = "secret_store.references"
REFERENCES = {"llm.openrouter.api_key": "/shared/env/LAB_OPENROUTER_API_KEY"}


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_references_map_is_set_and_lands_in_the_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(KEY, REFERENCES))
    ((_, raw),) = bus.on(result.loaded_topic)
    record = json.loads(raw)
    assert record["document"] == {"secret_store": {"references": REFERENCES}}
    assert "secret_store/references" in record["operator_paths"]


@pytest.mark.parametrize(
    "bad",
    [
        {"llm.openrouter.api_key": "LAB_OPENROUTER_API_KEY"},
        {"llm.openrouter.api_key": "/elsewhere/LAB_OPENROUTER_API_KEY"},
        {"llm.openrouter.api_key": "/shared/env/../secret"},
        {"llm.openrouter.api_key": "/shared/env/"},
        {"llm.openrouter.api_key": "sk-or-v1-not-a-path"},
        {"llm.openrouter.api_key": 7},
        {"": "/shared/env/LAB_OPENROUTER_API_KEY"},
        ["/shared/env/LAB_OPENROUTER_API_KEY"],
    ],
)
async def test_anything_that_is_not_an_env_path_is_refused_with_nothing_written(
    bad: object,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, bad))
    assert bus.published == []


async def test_a_key_under_secret_store_that_is_not_declared_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("secret_store.provider", "infisical"))
    assert bus.published == []
