# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dev deploy reading's whole overlay document is a declared setting (OMN-27834)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from pydantic import JsonValue

from omnimarket.nodes.node_dev_deploy_reading_effect.overlay import (
    ModelDevDeployReadingOverlay,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

READING = "node_dev_deploy_reading_effect"
EXAMPLE = yaml.safe_load(
    (
        Path(__file__).resolve().parents[4]
        / "src/omnimarket/nodes/node_dev_deploy_reading_effect/overlay.example.yaml"
    ).read_text(encoding="utf-8")
)


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": READING, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_reading_document_as_a_whole_document() -> None:
    rows = [r for r in contract()["settable_settings"] if r["overlay_id"] == READING]
    assert [(r["key"], r["whole_document"]) for r in rows] == [("overlay", True)]


def test_the_example_is_a_valid_reading_overlay() -> None:
    ModelDevDeployReadingOverlay.model_validate(EXAMPLE)


async def test_the_whole_reading_document_is_set_and_lands_in_the_record() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req("overlay", EXAMPLE))
    ((_, raw),) = bus.on(result.loaded_topic)
    document = json.loads(raw)["document"]
    assert document["deploy_agent"]["namespace"] == EXAMPLE["deploy_agent"]["namespace"]
    assert document["probe"]["health_url"] == EXAMPLE["probe"]["health_url"]


async def test_a_document_missing_required_sections_is_refused_with_nothing_written() -> (
    None
):
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req("overlay", {"deploy_agent": {"namespace": "dev"}}))
    assert bus.published == []


async def test_an_undeclared_key_of_the_reading_is_still_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("deploy_agent.namespace", "dev"))
    assert bus.published == []
