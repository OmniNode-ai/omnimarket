# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job-log filler's scheduled_workflows list is set through the settings store (OMN-23032)."""

from __future__ import annotations

import json
from importlib import resources
from typing import Any

import pytest
import yaml

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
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

OVERLAY = "node_job_log_filler_effect"
KEY = "scheduled_workflows"
ROW = {
    "repo": "example-owner/example-repo",
    "workflow": "example-check.yml",
    "default_branch": "dev",
}


def filler_document() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{OVERLAY}")
        .joinpath("overlay.example.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def filler_record() -> dict[str, Any]:
    document = filler_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY}@abc123",
        loaded_by="seed",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": KEY, "value": value, "actor": ACTOR}
    )


@pytest.mark.parametrize("rows", [[ROW], [ROW, {**ROW, "max_runs": 5}], []])
async def test_the_scheduled_workflows_list_is_stored_beside_every_other_key(
    rows: list[dict[str, object]],
) -> None:
    handler, bus, _ = build(live={OVERLAY: filler_record()})

    result = await handler.handle(request(rows))

    published = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert published["document"] == {**filler_document(), KEY: rows}
    assert KEY in published["operator_paths"]


@pytest.mark.parametrize(
    "value",
    [
        [{k: v for k, v in ROW.items() if k != "repo"}],
        [{k: v for k, v in ROW.items() if k != "workflow"}],
        [{k: v for k, v in ROW.items() if k != "default_branch"}],
        [{**ROW, "repo": ""}],
        [{**ROW, "workflow": ""}],
        [{**ROW, "max_runs": 0}],
        [{**ROW, "schedule": "hourly"}],
        ["example-owner/example-repo:example-check.yml"],
        ROW,
    ],
)
async def test_a_row_that_is_not_a_repository_and_workflow_is_refused(
    value: object,
) -> None:
    handler, bus, _ = build(live={OVERLAY: filler_record()})

    with pytest.raises(SettingValueInvalidError):
        await handler.handle(request(value))

    assert bus.published == []


async def test_a_store_with_no_record_of_the_filler_overlay_is_not_given_one() -> None:
    # A stored record replaces the overlay file whole, so a record holding only this key would stop the filler.
    handler, bus, _ = build(live={})

    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(request([ROW]))

    assert bus.published == []
