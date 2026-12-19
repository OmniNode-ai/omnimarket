# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader's keep-list is a declared store setting: ``kept`` of ``overlay_store_keep_list`` (OMN-20804).

The reader's overlay file only bootstraps, so a new kept overlay is a store write. The first set creates the record; a policy the
reader's model refuses is refused with nothing written.
"""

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
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY_ID = "overlay_store_keep_list"
KEEP: dict[str, JsonValue] = {
    "node_umbrella_ticket_compute": {"stale_after_s": 21600, "on_stale": "read"},
    "claude_harness_tiers": {"stale_after_s": 21600, "on_stale": "read"},
}


def req(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": "kept", "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_keep_list_setting_no_loader_asserts() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert [row["key"] for row in rows] == ["kept"]
    assert rows[0]["loader_asserted"] is False


async def test_the_first_set_creates_the_record_holding_the_mapping() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(KEEP))
    assert result.setting_path == "kept"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["overlay_id"] == OVERLAY_ID
    assert row["document"]["kept"] == KEEP


async def test_a_policy_the_reader_refuses_is_refused_and_nothing_is_written() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req({"x": {"stale_after_s": 0, "on_stale": "never"}}))
    assert bus.published == []
