# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The automation liveness sources declaration is a declared setting (OMN-20804).

The first set takes the whole document, because the declaration has required keys and the store holds no record of it; a later set
changes the ``sources`` list alone, which is how a line for a deleted installer leaves.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_automation_liveness_overlay_check_compute.models import (
    ModelAutomationLivenessSources,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    OverlayNotInStoreError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.nodes.node_automation_liveness_overlay_check_compute.support import (
    sources_yaml,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "automation_liveness_sources"
GONE = ("omnibase_infra", "deploy/gone.sh", ("onex-a.timer",))
KEPT = ("omnibase_infra", "deploy/kept.sh", ("onex-b.timer",))


def declaration(*sources: tuple[str, str, tuple[str, ...]]) -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load(sources_yaml(*sources))
    return document


def req(key: str, value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": key, "value": value, "actor": ACTOR}
    )


async def test_the_whole_declaration_is_set_in_an_empty_store() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(req("declaration", declaration(GONE, KEPT)))
    document = json.loads(bus.on(result.loaded_topic)[-1][1])["document"]
    loaded = ModelAutomationLivenessSources.model_validate(document)
    assert [source.path for source in loaded.sources] == [GONE[1], KEPT[1]]


async def test_the_list_alone_is_refused_while_the_store_holds_no_declaration() -> None:
    handler, bus, _ = build({})
    with pytest.raises(OverlayNotInStoreError):
        await handler.handle(req("sources", declaration(KEPT)["sources"]))
    assert bus.published == []


async def test_a_line_for_a_repository_the_scan_does_not_cover_writes_nothing() -> None:
    uncovered = declaration(KEPT)
    uncovered["sources"][0]["repository"] = "not_scanned"
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("declaration", uncovered))
    assert bus.published == []
