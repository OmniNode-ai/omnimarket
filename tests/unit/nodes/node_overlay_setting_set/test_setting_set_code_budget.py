# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The code budget overlay is declared settable (OMN-21344).

The packaged routing ladder takes each local rung's input window from the code budget overlay's ``input_ceilings``, read from the
settings store on the delegation request path. A store with no record of that overlay drops every local rung, so tier ``local`` is
empty and a placed backend naming ``local-coder`` is refused (OMN-19215). The overlay must therefore be settable in the store.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.models.model_delegation_code_budget import ModelCodeBudgetOverlay
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

OVERLAY = "node_delegation_code_budget_compute"
DOCUMENT = {
    "class_budgets_s": {"code_generation": 600, "summarization": 180},
    "sizing_margin": 1.5,
    "round_up_to_s": 60,
    "min_completed_samples": 5,
    "ceiling_s": 600,
    "input_ceilings": {
        "local-coder": {"summarization": 269312, "code_generation": 269312},
        "local-heavy-reasoning": {"research": 269312},
    },
}


def req(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY, "key": "code_budget", "value": value, "actor": ACTOR}
    )


async def test_the_code_budget_document_is_set_in_the_store_and_reads_back() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(DOCUMENT))
    record = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert record["document"] == DOCUMENT
    loaded = ModelCodeBudgetOverlay.model_validate(record["document"])
    assert loaded.input_ceilings["local-coder"]["summarization"] == 269312


async def test_a_code_budget_document_without_input_ceilings_writes_nothing() -> None:
    handler, bus, _ = build(live={})
    bad = {k: v for k, v in DOCUMENT.items() if k != "input_ceilings"}
    with pytest.raises((SettingValueInvalidError, SettingNotDeclaredError)):
        await handler.handle(req(bad))
    assert bus.published == []


async def test_the_declaration_is_the_code_budget_not_a_sibling_key() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(
            ModelOverlaySettingSetRequest.model_validate(
                {
                    "overlay_id": OVERLAY,
                    "key": "input_ceilings",
                    "value": DOCUMENT["input_ceilings"],
                    "actor": ACTOR,
                }
            )
        )
    assert bus.published == []
