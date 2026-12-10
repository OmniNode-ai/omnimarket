# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation check regression scan's ``ledger_read`` is a declared setting, so its reader changes in the store and never by a file.

The dev runtime served ``route: command`` from its stored record, the command hid the runtime's broker login and every scan
tick ended in an OSError; the key was not declared settable, so the store could not carry the bus route (read of 2026-12-10).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelRegressionSettings,
)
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
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_delegation_check_transition_effect"
KEY = "ledger_read"
MODEL = "omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression:ModelRegressionSettings"
STORED_COMMAND_ROUTE: dict[str, JsonValue] = {
    "route": "command",
    "command_env": "ONEX_LEDGER_BUS_READ_COMMAND",
    "timeout_seconds": 120,
    "row_limit": 20000,
}
BUS_ROUTE: dict[str, JsonValue] = {
    "route": "bus",
    "bus_lane": "dev",
    "timeout_seconds": 120,
    "row_limit": 20000,
}


def stored_document() -> dict[str, JsonValue]:
    """The served record's shape: the command route the dev store held."""
    return {
        "alarm_lane": "orchestrator-31d9-swarm",
        "owner": "orchestrator-31d9-swarm",
        "ledger_read": STORED_COMMAND_ROUTE,
        "checks": [
            {
                "check_id": "C11",
                "repository": "OmniNode-ai/omnibase_infra",
                "workflow": "chain-canary-c11-negative-paths.yml",
                "interval_seconds": 3600,
            }
        ],
    }


def stored_record() -> dict[str, Any]:
    document = stored_document()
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


def test_the_contract_declares_the_ledger_read_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == KEY
    ]
    assert [(row["path"], row["document_model"]) for row in rows] == [(KEY, MODEL)]


async def test_the_bus_route_is_set_in_place_of_the_stored_command_route() -> None:
    handler, bus, _ = build({OVERLAY_ID: stored_record()})
    result = await handler.handle(request(BUS_ROUTE))
    assert result.setting_path == KEY
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    records = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert records[0]["document"]["ledger_read"] == BUS_ROUTE
    ModelRegressionSettings.model_validate(records[0]["document"])


@pytest.mark.parametrize(
    "value",
    [{"route": "telepathy"}, {"route": "bus", "timeout_seconds": 0}, "bus", None],
)
async def test_an_invalid_route_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: stored_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(value))
    assert bus.published == []


async def test_a_first_record_is_the_whole_deployment_document_with_the_bus_route() -> (
    None
):
    """The store holds none today: the whole overlay is set once, then ``ledger_read`` moves one key of it."""
    handler, bus, _ = build({})
    document = stored_document() | {"ledger_read": BUS_ROUTE, "registry_root": "/app"}
    whole = ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": "overlay", "value": document, "actor": ACTOR}
    )
    result = await handler.handle(whole)
    assert result.previous_present is False
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    records = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert records[0]["document"] == document


async def test_a_first_record_that_fails_the_model_is_refused() -> None:
    handler, bus, _ = build({})
    bad = ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": OVERLAY_ID,
            "key": "overlay",
            "value": {"owner": "x"},
            "actor": ACTOR,
        }
    )
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(bad)
    assert bus.published == []
