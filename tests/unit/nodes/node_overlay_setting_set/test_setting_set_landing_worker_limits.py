# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing worker's clock is declared settable (OMN-26903).

A landing fix worker's lease used to be 45 minutes from dispatch with the push reserve cut off its end, so a worker that waited a median of
13.6 minutes (up to 25) for a host slot had 2 to 15 minutes left for its engine. The wait bound, the engine's least working time, the push
reserve, the start minimum, the lease cap and the re-stamp margin are settings, read from the store by the landing controller, so a value
changes with no merge and no deploy (operator RULING 2026-12-10T12:18:31Z).
"""

from __future__ import annotations

import json

import pytest

from omnimarket.models.overlay_keys.model_overlay_documents import (
    ModelLandingWorkerLimitsOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "landing_worker_limits"
DOCUMENT = {
    "wait_max_s": 1800,
    "engine_min_s": 2700,
    "push_reserve_s": 2700,
    "start_min_s": 800,
    "lease_cap_s": 9900,
    "restamp_margin_s": 600,
    "lane_mem_gib": 16,
    "push_timeout_s": 2700,
}


def req(value: object, key: str = "limits") -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_limits_document_is_set_in_the_store_and_reads_back() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(DOCUMENT))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == DOCUMENT
    assert (
        ModelLandingWorkerLimitsOverlay.model_validate(record["document"]).engine_min_s
        == 2700
    )


@pytest.mark.parametrize(
    "bad",
    [
        {
            k: v for k, v in DOCUMENT.items() if k != "push_reserve_s"
        },  # a key missing: no default lives here
        {**DOCUMENT, "wait_max_s": 0},
        {**DOCUMENT, "start_min_s": 3000},  # past the engine's least working time
        {**DOCUMENT, "lease_cap_s": 6000},  # a lease that passes its cap
        {**DOCUMENT, "engine_min": 1},
        {
            k: v for k, v in DOCUMENT.items() if k != "push_timeout_s"
        },  # push_timeout_s missing
        {**DOCUMENT, "lane_mem_gib": 0},  # below the guard floor
        {**DOCUMENT, "lane_mem_gib": 33},  # above the guard ceiling
        {**DOCUMENT, "push_reserve_s": 1800},  # reserve below the push timeout
    ],
)
async def test_a_document_that_is_not_a_clock_writes_nothing(
    bad: dict[str, int],
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises((SettingValueInvalidError, SettingNotDeclaredError)):
        await handler.handle(req(bad))
    assert bus.published == []


async def test_the_declaration_is_the_whole_document_not_a_sibling_key() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req(1800, key="wait_max_s"))
    assert bus.published == []


def test_the_reader_free_default_document_validates() -> None:
    default = {
        "wait_max_s": 1800,
        "engine_min_s": 2700,
        "push_reserve_s": 2700,
        "start_min_s": 800,
        "lease_cap_s": 9900,
        "restamp_margin_s": 600,
        "lane_mem_gib": 16,
        "push_timeout_s": 2700,
    }
    limits = ModelLandingWorkerLimitsOverlay.model_validate(default)
    assert limits.lane_mem_gib == 16
    assert limits.push_timeout_s == 2700
