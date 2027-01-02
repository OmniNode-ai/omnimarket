# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Only a valid wall limit can change, preserving every sibling (OMN-28340)."""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.models.model_code_edit_loop_overlay import CODE_EDIT_LOOP_OVERLAY_ID
from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("value", "accepted"),
    [(1, True), (7200, True), (0, False), (7201, False), (True, False), ("32", False)],
)
async def test_change_loop_wall_only(value: JsonValue, accepted: bool) -> None:
    name = CODE_EDIT_LOOP_OVERLAY_ID
    document: dict[str, JsonValue] = {
        "max_turns": 3,
        "check_timeout_seconds": 25,
        "max_no_change_finishes": 2,
    }
    record = ModelOverlayStoreRecord(
        overlay_id=name,
        digest=document_digest(document),
        document=document,
        source_ref=f"{name}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    )
    handler, bus, _ = build({name: record.model_dump(mode="json")})
    key = "wall_budget_seconds"
    request = ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": name, "actor": ACTOR, "key": key, "value": value}
    )
    if not accepted:
        with pytest.raises(SettingValueInvalidError):
            await handler.handle(request)
        assert not bus.published
        return
    result = await handler.handle(request)
    assert result.setting_path == key
    stored = [json.loads(v) for _, _, v in bus.published]
    written = next(r["document"] for r in stored if r.get("overlay_id") == name)
    assert written == {**document, key: value}
