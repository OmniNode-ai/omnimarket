# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The automation liveness overlay's entries are a declared setting (OMN-20804).

The overlay file only bootstraps (RULING 2026-12-10T12:18:31Z): an entry for a new unit is set in the settings store.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml

from omnimarket.models.liveness.model_automation_liveness import (
    ModelAutomationLivenessOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_automation_liveness_overlay_check_compute.support import (
    entry_yaml,
    overlay_yaml,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "automation_liveness"
NAMES = ("onex-set-a", "onex-set-b", "onex-set-c", "onex-set-d")


def entries(*names: str) -> list[dict[str, Any]]:
    document: dict[str, Any] = yaml.safe_load(
        overlay_yaml(*(entry_yaml(name) for name in names))
    )
    processes: list[dict[str, Any]] = json.loads(json.dumps(document["processes"]))
    return processes


def req(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": "processes", "value": value, "actor": ACTOR}
    )


async def test_four_entries_are_set_in_an_empty_store_and_read_back() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(req(entries(*NAMES)))
    document = json.loads(bus.on(result.loaded_topic)[-1][1])["document"]
    loaded = ModelAutomationLivenessOverlay.model_validate(document)
    assert [entry.process_id for entry in loaded.processes] == [
        item["process_id"] for item in entries(*NAMES)
    ]
    assert len(loaded.processes) == len(NAMES)


async def test_an_entry_with_a_broken_deadline_writes_nothing() -> None:
    broken = entries("onex-set-a")
    broken[0]["alarm_deadline_seconds"] = 1
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(broken))
    assert bus.published == []
