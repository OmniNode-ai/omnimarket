# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The number of records a node works on at once is a settable setting (OMN-28283).

The runtime reads the overlay ``runtime_consume_concurrency``, but the settings
command refused to write it: no declared row named it.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from omnibase_infra.runtime.auto_wiring.models.model_consume_concurrency import (
    ModelConsumeConcurrency,
)
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_consume_concurrency_overlay import (
    ModelConsumeConcurrencyOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "runtime_consume_concurrency"
VALUE = {
    "node_example_orchestrator": {"max_in_flight_records": 8},
    "node_example_effect": {"max_in_flight_records": 1},
}


def _request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": "document", "value": value, "actor": ACTOR}
    )


async def test_the_first_set_creates_the_record_the_runtime_reads() -> None:
    handler, bus, _ = build({})
    await handler.handle(_request(VALUE))
    stored = [json.loads(value) for _topic, _key, value in bus.published]
    record: dict[str, Any] = next(
        row for row in stored if row.get("overlay_id") == OVERLAY
    )
    assert record["document"] == VALUE
    for entry in record["document"].values():
        assert ModelConsumeConcurrency.model_validate(entry).max_in_flight_records


@pytest.mark.parametrize(
    "value",
    [
        pytest.param({}, id="no entry"),
        pytest.param({"node_example_effect": {}}, id="an entry without its number"),
        pytest.param(
            {"node_example_effect": {"max_in_flight_records": 0}}, id="under one"
        ),
        pytest.param(
            {"node_example_effect": {"max_in_flight_records": 65}},
            id="over the runtime's own limit",
        ),
        pytest.param(
            {"node_example_effect": {"max_in_flight_records": 8, "per": "topic"}},
            id="an unknown field",
        ),
        pytest.param({"Node Example": {"max_in_flight_records": 8}}, id="not a name"),
    ],
)
async def test_a_document_the_runtime_cannot_use_is_refused(value: object) -> None:
    with pytest.raises(ValidationError):
        ModelConsumeConcurrencyOverlay.model_validate(value)
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []
