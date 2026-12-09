# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation routing overlay's ``local_endpoints`` is a declared setting: a routing change is a store write.

A valid set of local backend rows is stored with the path marked operator-set, so the hourly loader keeps it; a row the
routing overlay model refuses (a pin-only local rung, a row with no served model) is refused with nothing written.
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
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "delegation_routing"
KEY = "local_endpoints"
MODEL = "omnimarket.models.delegation.model_delegation_routing_overlay:ModelDelegationRoutingOverlay"
ENDPOINT = "http://192.0.2.10:8112/v1/chat/completions"


def _row(backend_id: str, model_name: str = "model-b") -> dict[str, JsonValue]:
    return {
        "backend_id": backend_id,
        "provider": "local",
        "tier": "local",
        "endpoint_url": ENDPOINT,
        "model_name": model_name,
    }


def routing_record() -> dict[str, Any]:
    document: dict[str, JsonValue] = {
        "schema_version": "delegation_routing_overlay.v1",
        "local_endpoints": {"backends": [_row("local-coder", "model-a")]},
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


def test_the_contract_declares_the_local_endpoints_row() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    # OMN-24052 adds the per-backend rows beside the local_endpoints row.
    assert (rows[0]["key"], rows[0]["path"], rows[0]["document_model"]) == (
        KEY,
        KEY,
        MODEL,
    )
    # The loader lists the overlay, so the live-record age bound applies.
    assert rows[0].get("loader_asserted", True) is True


async def test_valid_local_rows_are_stored_as_operator_set() -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    value: JsonValue = {
        "backends": [_row("local-coder"), _row("local-heavy-reasoning")]
    }
    result = await handler.handle(request(value))
    assert result.setting_path == KEY
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    records = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert records[0]["document"]["local_endpoints"] == value
    assert records[0]["operator_paths"] == [KEY]


@pytest.mark.parametrize(
    "value",
    [
        {"backends": [{**_row("local-coder"), "explicit_pin_only": True}]},
        {"backends": [{**_row("local-coder"), "model_name": ""}]},
        {"backends": [_row("local-coder"), _row("local-coder")]},
        {"backends": []},
        [],
    ],
)
async def test_an_invalid_local_endpoints_value_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(value))
    assert bus.published == []


def _added_row(**stated: JsonValue) -> dict[str, JsonValue]:
    """A row for a backend the committed contract does not declare (an ADDED backend)."""
    row: dict[str, JsonValue] = {
        **_row("local-added-chat"),
        "max_tokens": 16384,
        "timeout_ms": 300000,
        "secret_ref": None,
    }
    row.update(stated)
    return {key: value for key, value in row.items() if value != "<absent>"}


async def test_an_added_local_row_that_states_timeout_ms_is_stored() -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    value: JsonValue = {"backends": [_added_row()]}
    await handler.handle(request(value))
    assert bus.published != []


@pytest.mark.parametrize("missing", ["timeout_ms", "max_tokens"])
async def test_an_added_local_row_without_a_loader_required_field_is_refused(
    missing: str,
) -> None:
    """The routing loader refuses an added row lacking these (OverlayBackendIncompleteError) before the first rung.

    The store refuses the same row at the set, so it never reaches the loader.
    """
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            request({"backends": [_added_row(**{missing: "<absent>"})]})
        )
    assert bus.published == []
