# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command door's whole document (claims, tenants, limits) is a declared setting, set in the store in place of an overlay file."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

DOOR = "node_gateway_command_door_effect"
EXAMPLE = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_gateway_command_door_effect/overlay.example.yaml"
    ).read_text(encoding="utf-8")
)


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": DOOR, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_door_document() -> None:
    rows = {(r["overlay_id"], r["key"]) for r in contract()["settable_settings"]}
    assert (DOOR, "door") in rows


async def test_the_whole_door_document_is_set_and_lands_in_the_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req("door", EXAMPLE))
    ((_, raw),) = bus.on(result.loaded_topic)
    document = json.loads(raw)["document"]
    assert document["tenants"][0]["tenant_slug"] == EXAMPLE["tenants"][0]["tenant_slug"]
    assert document["claims"]["jwks_keys"] == EXAMPLE["claims"]["jwks_keys"]


async def test_a_document_with_no_key_or_tenant_is_refused_with_nothing_written() -> (
    None
):
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("door", {"claims": {}}))
    assert bus.published == []


async def test_an_undeclared_key_of_the_door_is_still_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("claims", "x"))
    assert bus.published == []
