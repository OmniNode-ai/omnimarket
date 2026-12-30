# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The number of lab provers side by side per repository is a declared setting of the settings store (OMN-27211)."""

from __future__ import annotations

import json
from datetime import UTC, datetime

import pytest

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY_ID = "node_pr_landing_lab_prover_effect"


def _request(
    value: object, key: str = "provers_per_repo"
) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


async def test_three_provers_is_set_on_a_store_with_no_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(_request(3))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["overlay_id"] == OVERLAY_ID
    assert record["document"] == {"provers_per_repo": 3}


@pytest.mark.parametrize("value", [1, 50])
async def test_one_and_a_large_number_are_stored_and_read_back(value: int) -> None:
    handler, _, loop = build(live={})
    await handler.handle(_request(value))
    stored = await loop.store.read_current(OVERLAY_ID)
    assert stored is not None
    assert stored["document"] == {"provers_per_repo": value}


@pytest.mark.parametrize("value", [0, -1, "3", True, 2.5, None])
async def test_a_value_that_is_not_a_whole_number_of_one_or_more_is_refused(
    value: object,
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []


async def test_another_key_of_the_record_is_not_declared() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(_request(3, key="provers"))
    assert bus.published == []


async def test_an_old_record_takes_a_new_number() -> None:
    """Only a set writes this record, so the age bound of a loader-asserted record does not apply to it."""
    document = {"provers_per_repo": 3}
    old = ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=datetime(2026, 1, 1, tzinfo=UTC),
    ).model_dump(mode="json")
    handler, bus, _ = build(live={OVERLAY_ID: old})
    result = await handler.handle(_request(2))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == {"provers_per_repo": 2}


async def test_a_record_holding_an_unknown_field_is_refused_and_nothing_is_written() -> (
    None
):
    document = {"provers_per_repo": 3, "unknown_field": 1}
    stored = ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=datetime(2026, 1, 1, tzinfo=UTC),
    ).model_dump(mode="json")
    handler, bus, _ = build(live={OVERLAY_ID: stored})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(2))
    assert bus.published == []
