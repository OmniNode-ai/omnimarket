# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The item owner dispatcher's settings record is a declared setting (OMN-25981).

The record is the node's whole overlay document, so it is set as one value under ``document`` and validated by the model
the node loads it with. The set here runs over the loopback store: nothing reaches a broker or a real store.

Exemplar followed: test_run_receipts_setting_omn27747.py (the contract row, then the handler over the loopback store).
"""

from __future__ import annotations

import json
from importlib import resources

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.nodes.node_item_owner_dispatch_effect.overlay import (
    NODE_NAME,
    ModelItemOwnerOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
    load_settable_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

KEY = "document"
MODEL = f"{ModelItemOwnerOverlay.__module__}:{ModelItemOwnerOverlay.__name__}"


def _document() -> dict[str, JsonValue]:
    """The example overlay the node ships: synthetic values, every key present."""
    text = (
        resources.files(f"omnimarket.nodes.{NODE_NAME}")
        .joinpath("overlay.example.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, JsonValue] = yaml.safe_load(text)
    return loaded


def _request(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": NODE_NAME, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_settings_verb_lists_the_record_as_one_whole_document() -> None:
    rows = [
        spec
        for spec in load_settable_settings(contract())
        if spec.overlay_id == NODE_NAME
    ]
    assert [(r.key, r.path, r.document_model) for r in rows] == [(KEY, KEY, MODEL)]
    assert rows[0].whole_document
    assert rows[0].first_document == {}
    assert not rows[0].loader_asserted


async def test_dry_run_on_an_empty_store_writes_a_record_the_node_loads() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(_request(_document()))
    assert result.previous_present is False
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == NODE_NAME)
    assert record["based_on_revision"] == 0
    assert ModelItemOwnerOverlay.model_validate(record["document"]) == (
        ModelItemOwnerOverlay.model_validate(_document())
    )


@pytest.mark.parametrize(
    "value",
    [{}, {"backend": "runtime"}, "runtime", {**_document(), "unknown": 1}],
    ids=["empty", "partial", "not-a-mapping", "extra-key"],
)
async def test_value_the_node_cannot_load_is_refused(value: JsonValue) -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_request(value))
    assert bus.published == []
