# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Claude client version every lab host runs is one declared setting on the lab_hosts overlay (OMN-28145).

The client decides which model the lane names resolve to, so a new model release is one set of this key. A value that
is not a version is refused with nothing written.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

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

OVERLAY_ID = "lab_hosts"
KEY = "claude_client_version"


def hosts_record() -> dict[str, Any]:
    document: dict[str, JsonValue] = {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [{"name": "host-a", "target": "host-a"}],
    }
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": KEY, "value": value, "actor": ACTOR}
    )


async def test_the_client_version_is_set_for_the_whole_table() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(request("2.1.354"))
    assert result.setting_path == KEY
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"][KEY] == "2.1.354"
    assert record["document"]["hosts"] == [{"name": "host-a", "target": "host-a"}]
    assert record["operator_paths"] == [KEY]


@pytest.mark.parametrize("value", ["latest", "2.1", "2.1.354; true", "", 2])
async def test_a_value_that_is_not_a_version_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(value))
    assert bus.published == []
