# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delegation routing overlay's ``rung_eval_backends`` is a declared setting (OMN-28910).

The nightly rung eval reads which backend each rung is pinned to from this key, so a set stores the mapping with the path
marked operator-set; a value the routing overlay model refuses is refused with nothing written.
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
from tests.unit.nodes.node_overlay_setting_set.test_setting_set_delegation_routing_local_endpoints import (
    MODEL,
    OVERLAY_ID,
    routing_record,
)

pytestmark = pytest.mark.unit

KEY = "rung_eval_backends"
VALUE: dict[str, JsonValue] = {"rung-a": "backend-a", "rung-b": "backend-b"}


def request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_row_as_its_neighbours_are_declared() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID and row["key"] == KEY
    ]
    assert [(row["path"], row["document_model"]) for row in rows] == [(KEY, MODEL)]
    # The loader lists the overlay, so the live-record age bound applies.
    assert rows[0].get("loader_asserted", True) is True


@pytest.mark.parametrize("records", [{OVERLAY_ID: routing_record()}, {}])
async def test_the_mapping_is_stored_as_operator_set(
    records: dict[str, dict[str, object]],
) -> None:
    handler, bus, _ = build(records)
    result = await handler.handle(request(VALUE))
    assert result.setting_path == KEY
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    written = [row for row in stored if row.get("overlay_id") == OVERLAY_ID]
    assert written[0]["document"][KEY] == VALUE
    assert written[0]["operator_paths"] == [KEY]


@pytest.mark.parametrize("value", [["backend-a"], "backend-a", {"rung-a": 1}])
async def test_a_value_that_is_no_mapping_of_names_is_refused(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: routing_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(value))
    assert bus.published == []
