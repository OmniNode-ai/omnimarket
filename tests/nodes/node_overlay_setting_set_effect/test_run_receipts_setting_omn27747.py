# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane result sweep's receipts directory is a settable setting (OMN-27747).

Exemplar followed: tests/unit/nodes/node_overlay_setting_set/test_setting_set_lab_hosts_cap.py (the contract row, then the
handler over the loopback store).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_lane_result_sweep_effect.overlay import (
    NODE_NAME,
    ModelLaneResultSweepOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_lane_result_sweep_effect.lane_result_sweep_support import overlay
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

KEY = "run_receipts.directory_env"
MODEL = f"omnimarket.nodes.node_lane_result_sweep_effect.overlay:{ModelLaneResultSweepOverlay.__name__}"


def _document() -> dict[str, JsonValue]:
    document: dict[str, JsonValue] = json.loads(
        overlay().model_dump_json(exclude_none=True)
    )
    document["run_receipts"] = {"directory_env": "OLD_RECEIPT_DIR"}
    return document


def _record() -> dict[str, Any]:
    document = _document()
    return ModelOverlayStoreRecord(
        overlay_id=NODE_NAME,
        digest=document_digest(document),
        document=document,
        source_ref=f"{NODE_NAME}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_run_receipts_declared_row_resolves_to_the_overlay_route() -> None:
    rows = [
        row for row in contract()["settable_settings"] if row["overlay_id"] == NODE_NAME
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        (KEY, "run_receipts/directory_env", MODEL),
        ("document", "document", MODEL),
    ]
    assert rows[1]["whole_document"] is True


async def test_run_receipts_value_a_variable_name_is_accepted_and_loads() -> None:
    handler, bus, _ = build({NODE_NAME: _record()})
    result = await handler.handle(_request("LANE_RECEIPT_DIR"))
    assert result.setting_path == "run_receipts/directory_env"
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == NODE_NAME)
    loaded = ModelLaneResultSweepOverlay.model_validate(record["document"])
    assert loaded.run_receipts is not None
    assert loaded.run_receipts.directory_env == "LANE_RECEIPT_DIR"


@pytest.mark.parametrize("value", ["", 5, None, ["X"], True, {"a": "b"}])
async def test_run_receipts_value_not_a_non_empty_string_is_refused(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({NODE_NAME: _record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []
