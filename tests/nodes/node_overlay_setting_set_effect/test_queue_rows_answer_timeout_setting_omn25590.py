# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue rows node's answer time limit is a settable setting (OMN-25590).

Exemplar followed: test_p0_checks_setting_omn28115.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

OVERLAY = "node_floor_fill_queue_rows_effect"
KEY = "answer_timeout_seconds"
MODEL = "omnimarket.models.floor_fill_queue_rows:ModelFloorFillQueueRowsSendSettings"


def test_answer_timeout_row_is_declared() -> None:
    rows = [
        (r["key"], r["path"], r["document_model"])
        for r in contract()["settable_settings"]
        if r["overlay_id"] == OVERLAY
    ]
    assert rows == [(KEY, KEY, MODEL)]


async def test_answer_timeout_set_is_admitted_as_the_first_record() -> None:
    handler, bus, _ = build({})
    await handler.handle(
        ModelOverlaySettingSetRequest.model_validate(
            {"overlay_id": OVERLAY, "key": KEY, "value": 45, "actor": ACTOR}
        )
    )
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY)
    assert record["document"] == {KEY: 45}


async def test_answer_timeout_of_zero_is_not_stored() -> None:
    handler, bus, _ = build({})
    request = ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": 0, "actor": ACTOR}
    )
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request)
    assert bus.published == []
