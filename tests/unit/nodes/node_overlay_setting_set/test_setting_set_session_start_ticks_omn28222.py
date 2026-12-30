# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The session-start Concord inbox tick is turned off, retimed and routed through the settings store (OMN-28222)."""

from __future__ import annotations

import json
from typing import Any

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

OVERLAY = "session_start_ticks"
ROUTES = [{"topic": "example topic", "session": "example-session"}]


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


def removal(key: str) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "remove": True, "actor": ACTOR}
    )


def stored(bus: Any, topic: str) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(bus.on(topic)[-1][1])["document"]
    return document


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("enabled", False),
        ("cron", "23,53 * * * *"),
        ("skip_when_promptable", False),
        ("routes", ROUTES),
    ],
)
async def test_session_start_ticks_override_and_its_removal(
    field: str, value: object
) -> None:
    handler, bus, _ = build(live={})

    result = await handler.handle(req(f"concord_inbox_tick.{field}", value))
    assert stored(bus, result.loaded_topic)["concord_inbox_tick"] == {field: value}

    removed = await handler.handle(removal(f"concord_inbox_tick.{field}"))
    assert removed.previous_value == value
    # The record stays, with no override of the key: the reader takes its own default again.
    assert stored(bus, removed.loaded_topic)["concord_inbox_tick"] == {}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("enabled", "false"),
        ("skip_when_promptable", 0),
        ("cron", "every hour"),
        ("cron", "21,51 * * *"),
        ("cron", "21 * * * *\nPROMPT other"),
        ("routes", [{"topic": "example topic"}]),
        ("routes", [{"topic": "example topic", "session": "a\nb"}]),
        ("routes", [{"topic": " ", "session": "example-session"}]),
    ],
)
async def test_session_start_ticks_refuses_a_value_the_tick_cannot_use(
    field: str, value: object
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(f"concord_inbox_tick.{field}", value))
    assert bus.published == []


@pytest.mark.parametrize("field", ["agent_id", "workspace_id"])
async def test_session_start_ticks_declares_no_agent_or_workspace_id(
    field: str,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError, match=r"concord_inbox_tick\.routes"):
        await handler.handle(req(f"concord_inbox_tick.{field}", "x"))
    assert bus.published == []
