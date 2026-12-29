# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared-table silence limits are writable through the setting setter (OMN-19513).

Exemplar followed: test_setting_set_prove_running_first_document_omn24901.py (the whole-document row, then one key).
"""

from __future__ import annotations

import json

import pytest

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelTableSilenceSettings,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "projection_declared_table_silence"
DOCUMENT = {"max_silence_seconds": 3600, "read_timeout_seconds": 10}


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_first_document_is_stored_and_one_limit_is_then_set() -> None:
    handler, bus, _ = build(live={})
    first = await handler.handle(req("document", DOCUMENT))
    assert first.previous_present is False
    await handler.handle(req("max_silence_seconds", 7200))
    await handler.handle(req("read_timeout_seconds", 20))
    stored = json.loads(bus.on(first.loaded_topic)[-1][1])["document"]
    assert ModelTableSilenceSettings.model_validate(stored) == (
        ModelTableSilenceSettings(max_silence_seconds=7200, read_timeout_seconds=20)
    )


async def test_one_limit_on_an_empty_store_is_refused_with_nothing_written() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(req("max_silence_seconds", 3600))
    assert bus.published == []


@pytest.mark.parametrize(
    "document",
    [{"max_silence_seconds": 3600}, {**DOCUMENT, "max_silence_seconds": 0}],
    ids=["missing-limit", "zero-limit"],
)
async def test_an_unusable_document_is_refused_with_nothing_written(
    document: dict[str, int],
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("document", document))
    assert bus.published == []
