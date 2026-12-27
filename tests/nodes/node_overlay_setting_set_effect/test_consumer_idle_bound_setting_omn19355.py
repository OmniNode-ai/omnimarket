# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The idle listener's restart bound is a declared setting of the settings store (OMN-19355).

The event bus reads the record ``runtime_consumer_idle_bound`` once per bus through omnibase_infra's
``ModelConsumerIdleBoundSetting``. A number set through the handler is read back by that model, and a value
that is zero, negative or of the wrong shape is refused with nothing written.

Exemplar followed: test_setting_set_shutdown_drain_omn27109.py.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from omnibase_infra.models.event_bus.model_consumer_idle_bound_setting import (
    ModelConsumerIdleBoundSetting,
)

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlaySettingSetRefusedError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY_ID = "runtime_consumer_idle_bound"
KEY = "idle_seconds"


def _request(value: object, key: str = KEY) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


class _StoredRecord:
    """The one read the bus setting makes of a settings store."""

    def __init__(self, record: dict[str, Any]) -> None:
        self._record = record

    async def read_current(self, overlay_id: str) -> dict[str, Any] | None:
        return self._record if overlay_id == self._record["overlay_id"] else None


# Arbitrary fixture numbers, not the stored bound.
@pytest.mark.parametrize("value", [1, 17, 42.5])
async def test_a_set_number_is_read_back_by_the_bus_model(value: float) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_request(value))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])

    setting = await ModelConsumerIdleBoundSetting.read({}, store=_StoredRecord(record))

    assert setting is not None
    assert setting.idle_seconds == value


@pytest.mark.parametrize("value", [0, -1, -0.5, "42", True, None, {}, [42]])
async def test_a_bad_value_is_refused_with_nothing_written(value: object) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []


async def test_another_key_of_the_record_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(OverlaySettingSetRefusedError):
        await handler.handle(_request(17, key="other_seconds"))
    assert bus.published == []
