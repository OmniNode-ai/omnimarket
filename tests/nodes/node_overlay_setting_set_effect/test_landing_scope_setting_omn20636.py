# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The PR handoff's landing scope is a settable setting (OMN-20636).

Exemplar followed: test_host_reading_hosts_setting_omn27791.py (the contract row, then the handler over the
loopback store). The repository names below are synthetic.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.models.pr_handoff import ModelPrHandoffLandingScopeOverlay
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_pr_handoff_orchestrator.landing_scope import (
    LANDING_SCOPE_OVERLAY,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

KEY = "document"
MODEL = (
    "omnimarket.models.pr_handoff.model_pr_handoff_landing_scope:"
    f"{ModelPrHandoffLandingScopeOverlay.__name__}"
)


def _record(repo: str) -> dict[str, JsonValue]:
    return {
        "out_of_scope": {repo: "invented ruling"},
        "goal_admitted": {},
        "goal_admitted_bot_branches": {},
        "scope_file_sha256": "0" * 64,
    }


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": LANDING_SCOPE_OVERLAY,
            "key": KEY,
            "value": value,
            "actor": ACTOR,
        }
    )


def test_the_scope_is_declared_for_the_model_the_orchestrator_reads() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == LANDING_SCOPE_OVERLAY
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        (KEY, "document", MODEL)
    ]
    assert rows[0]["loader_asserted"] is False


async def test_a_first_set_on_an_empty_store_writes_a_document_the_reader_accepts() -> (
    None
):
    handler, bus, _ = build({})
    result = await handler.handle(_request(_record("synthetic-org/one")))
    assert result.setting_path == "document"
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(
        row for row in stored if row.get("overlay_id") == LANDING_SCOPE_OVERLAY
    )
    loaded = ModelPrHandoffLandingScopeOverlay.model_validate(record["document"])
    assert list(loaded.out_of_scope) == ["synthetic-org/one"]


async def test_a_blank_repository_name_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(_record(" ")))
    assert bus.published == []
