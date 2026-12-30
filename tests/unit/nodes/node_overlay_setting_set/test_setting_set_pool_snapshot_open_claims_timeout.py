# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pool snapshot's open-claims read time limit is a declared setting (OMN-27135).

The step's overlay file only bootstraps (RULING 2026-12-10T12:18:31Z): an operational bound is set in the settings store. The
open-claims read must finish inside the unit's own run limit, so its time limit is set to 44 seconds through this node.
"""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot_overlay import (
    OVERLAY_ID,
    ModelPoolSnapshotOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
)

pytestmark = pytest.mark.unit

KEY = "open_claims_read.timeout_seconds"


def pool_document() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{OVERLAY_ID}")
        .joinpath("overlay.redpanda.example.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return json.loads(json.dumps(loaded))


def pool_record() -> dict[str, Any]:
    document = pool_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_open_claims_time_limit_is_set_in_the_store_and_reads_back() -> None:
    handler, bus, _ = build({OVERLAY_ID: pool_record()})
    result = await handler.handle(req(KEY, 44))
    document = json.loads(bus.on(result.loaded_topic)[-1][1])["document"]
    assert document["open_claims_read"]["timeout_seconds"] == 44
    expected = pool_document()
    expected["open_claims_read"]["timeout_seconds"] = 44
    assert document == expected
    loaded = ModelPoolSnapshotOverlay.model_validate(document)
    assert loaded.open_claims_read is not None
    assert loaded.open_claims_read.timeout_seconds == 44


async def test_a_zero_time_limit_writes_nothing() -> None:
    handler, bus, _ = build({OVERLAY_ID: pool_record()})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, 0))
    assert bus.published == []


async def test_a_sibling_key_of_the_open_claims_read_is_not_declared() -> None:
    handler, bus, _ = build({OVERLAY_ID: pool_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("open_claims_read.command_env", "OTHER_ENV"))
    assert bus.published == []


async def test_a_store_with_no_record_takes_the_whole_pool_snapshot_document() -> None:
    handler, bus, _ = build({})
    document = pool_document()
    document["open_claims_read"]["timeout_seconds"] = 44
    result = await handler.handle(req("pool_snapshot", document))
    stored = json.loads(bus.on(result.loaded_topic)[-1][1])["document"]
    assert stored == document
    loaded = ModelPoolSnapshotOverlay.model_validate(stored)
    assert loaded.open_claims_read is not None
    assert loaded.open_claims_read.timeout_seconds == 44
