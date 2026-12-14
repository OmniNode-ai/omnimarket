# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal scope overlay's pull request lists are declared settings: a valid list is set through the store, an invalid one is refused with nothing written."""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "goal_scope"
MODEL = (
    "omnimarket.models.overlay_documents.model_goal_scope_overlay:ModelGoalScopeOverlay"
)
LIST_KEYS = ["prerequisite_prs", "in_scope_prs", "paused_prs"]


def scope_document() -> dict[str, JsonValue]:
    return {
        "overlay_version": "1.0.0",
        "ticket": "OMN-1",
        "ruling": "fixture ruling",
        "in_scope_repos": ["product"],
        "in_scope_prs": ["r#1"],
        "prerequisite_prs": ["r#7"],
        "paused_prs": ["r#2"],
    }


def scope_record() -> dict[str, Any]:
    document = scope_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


@pytest.mark.parametrize("key", LIST_KEYS)
def test_the_contract_declares_the_goal_scope_list_row(key: str) -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == key
    ]
    assert [(row["path"], row["document_model"]) for row in rows] == [(key, MODEL)]


@pytest.mark.parametrize("key", LIST_KEYS)
async def test_a_valid_list_of_pull_requests_is_set_and_stored(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: scope_record()})
    value: JsonValue = [
        "product#2182",
        "product#2231",
    ]
    result = await handler.handle(request(key, value))
    assert result.setting_path == key
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    records = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert records[0]["document"][key] == value
    assert records[0]["document"]["ruling"] == "fixture ruling"
    assert records[0]["operator_paths"] == [key]


@pytest.mark.parametrize(
    "value",
    [
        ["not-a-pr"],
        ["r#"],
        ["r#1 "],
        "r#1",
        {"r#1": True},
        ["r#1", 2],
        None,
        7,
    ],
)
async def test_an_invalid_list_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: scope_record()})
    with pytest.raises(SettingValueInvalidError, match="prerequisite_prs"):
        await handler.handle(request("prerequisite_prs", value))
    assert bus.published == []


@pytest.mark.parametrize("key", ["ruling", "in_scope_repos", "nope"])
async def test_an_undeclared_goal_scope_key_is_still_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: scope_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request(key, ["r#1"]))
    assert bus.published == []
