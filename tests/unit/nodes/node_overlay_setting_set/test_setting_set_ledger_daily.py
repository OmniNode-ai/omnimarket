# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily ledger snapshot's deployment values are a declared setting in the settings store (OMN-27588).

The overlay of the daily snapshot (hosts, the database login's variable name, store directories, the 26 hour freshness bound) lived only in a
directory on one host. It is settable through the store as one whole document, so the unit reads it with no file on a host
and a value changes with no merge (operator RULING 2026-12-10T12:18:31Z). The values here are synthetic.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import ModelDailyOverlay
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_work_ledger_copy_effect_daily"
EXAMPLE = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_work_ledger_copy_effect/overlay.daily.example.yaml"
)


def _document() -> dict[str, Any]:
    return cast("dict[str, Any]", yaml.safe_load(EXAMPLE.read_text()))


def req(value: object, key: str = "overlay") -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_daily_overlay_is_set_in_the_store_and_reads_back() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(_document()))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == ModelDailyOverlay.model_validate(
        _document()
    ).model_dump(mode="json")


@pytest.mark.parametrize("missing", ["source", "store", "report", "replica"])
async def test_a_document_missing_a_part_writes_nothing(missing: str) -> None:
    handler, bus, _ = build(live={})
    bad = {k: v for k, v in _document().items() if k != missing}
    with pytest.raises((SettingValueInvalidError, SettingNotDeclaredError)):
        await handler.handle(req(bad))
    assert bus.published == []


async def test_a_password_key_is_not_a_part_of_the_document() -> None:
    handler, bus, _ = build(live={})
    source = {**_document()["source"], "db_password": "x"}
    with pytest.raises((SettingValueInvalidError, SettingNotDeclaredError)):
        await handler.handle(req({**_document(), "source": source}))
    assert bus.published == []
