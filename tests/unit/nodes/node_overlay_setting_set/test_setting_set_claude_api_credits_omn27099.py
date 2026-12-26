# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Claude API spend limits are settings: accounts, amounts and routes, never a key value (OMN-27099)."""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY_ID = "claude_api_credits"


def _account(key_ref: str = "llm.anthropic.api_key_1") -> dict[str, JsonValue]:
    return {
        "monthly_usd": "200",
        "reserve_usd": "0",
        "cycle_anchor_at": "2026-12-01T00:00:00Z",
        "keys": [{"key_ref": key_ref}],
    }


def _set(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("month_days", 30),
        ("counter", {"connect_timeout_seconds": 5, "lock_timeout_ms": 5000}),
        (
            "counter",
            {
                "connect_timeout_seconds": 5,
                "lock_timeout_ms": 5000,
                "database": "7000000000000000000/invented",
            },
        ),
        ("accounts.one", _account()),
        ("never_send", ["an-invented-private-name"]),
    ],
)
async def test_each_setting_can_be_the_first_one_written(
    key: str, value: JsonValue
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_set(key, value))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    held = row["document"]
    for part in key.split("."):
        held = held[part]
    assert held == value


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("accounts.one", _account("sk-ant-api03-notaname")),
        ("month_days", 0),
        ("routes.code_review", "example-backend"),  # no never_send yet
    ],
)
async def test_a_value_that_would_miscount_writes_nothing(
    key: str, value: JsonValue
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set(key, value))
    assert bus.published == []
