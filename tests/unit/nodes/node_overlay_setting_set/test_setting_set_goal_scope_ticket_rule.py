# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal scope ticket rule's ``ticket_roots`` is a declared setting: a valid list is set through the store, an invalid one is refused with nothing written."""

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

OVERLAY_ID = "goal_scope_ticket_rule"
KEY = "ticket_roots"
MODEL = "omnimarket.models.overlay_documents.model_goal_scope_ticket_rule_overlay:ModelGoalScopeTicketRuleOverlay"


def rule_document() -> dict[str, JsonValue]:
    """The whole overlay document with every key the reader accepts."""
    return {
        "overlay_version": "1.0.0",
        "ticket": "OMN-1",
        "ruling": "fixture ruling",
        "endpoint": "https://linear.invalid/graphql",
        "cache_seconds": 60,
        "reads_per_tick": 4,
        "read_timeout_seconds": 5,
        "max_depth": 6,
        "ticket_roots": ["OMN-1", "OMN-2"],
    }


def rule_record() -> dict[str, Any]:
    document = rule_document()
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


def test_the_contract_declares_the_ticket_roots_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == KEY
    ]
    assert [(row["key"], row["path"], row["document_model"]) for row in rows] == [
        (KEY, KEY, MODEL)
    ]


async def test_a_valid_list_of_tickets_is_set_and_stored() -> None:
    handler, bus, _ = build({OVERLAY_ID: rule_record()})
    value: JsonValue = ["OMN-1", "OMN-2", "OMN-30"]
    result = await handler.handle(request(value))
    assert result.setting_path == KEY
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    records = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert records[0]["document"]["ticket_roots"] == value
    assert records[0]["operator_paths"] == [KEY]


@pytest.mark.parametrize(
    "value",
    [
        ["not-a-ticket"],
        ["OMN-1", "omn-2"],
        ["OMN-1 "],
        [],
        "OMN-1",
        {"OMN-1": True},
        ["OMN-1", 2],
        [True],
        None,
        7,
    ],
)
async def test_an_invalid_ticket_roots_value_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: rule_record()})
    with pytest.raises(SettingValueInvalidError, match="ticket_roots"):
        await handler.handle(request(value))
    assert bus.published == []


def test_the_contract_declares_the_read_bound_rows() -> None:
    rows = {
        row["key"]: (row["path"], row["document_model"])
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    }
    assert rows["reads_per_tick"] == ("reads_per_tick", MODEL)
    assert rows["cache_seconds"] == ("cache_seconds", MODEL)


@pytest.mark.parametrize("key", ["reads_per_tick", "cache_seconds"])
async def test_a_read_bound_is_set_and_stored(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: rule_record()})
    result = await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": OVERLAY_ID, "key": key, "value": 400, "actor": ACTOR}
        )
    )
    assert result.setting_path == key
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    records = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert records[0]["document"][key] == 400
    assert records[0]["document"]["ticket_roots"] == ["OMN-1", "OMN-2"]
    assert records[0]["operator_paths"] == [key]


@pytest.mark.parametrize("value", [0, -1, "400", 4.5, True, None, [400]])
async def test_an_invalid_reads_per_tick_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: rule_record()})
    with pytest.raises(SettingValueInvalidError, match="reads_per_tick"):
        await handler.handle(
            ModelOverlaySettingSetRequest.model_validate(
                {
                    "overlay_id": OVERLAY_ID,
                    "key": "reads_per_tick",
                    "value": value,
                    "actor": ACTOR,
                }
            )
        )
    assert bus.published == []


@pytest.mark.parametrize(
    "key", ["read_timeout_seconds", "max_depth", "endpoint", "nope"]
)
async def test_an_undeclared_key_of_the_rule_is_still_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: rule_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(
            ModelOverlaySettingSetRequest.model_validate(
                {"overlay_id": OVERLAY_ID, "key": key, "value": 5, "actor": ACTOR}
            )
        )
    assert bus.published == []
