# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The batch ingest door's ``tenants`` and the C15 / C28 probe values are declared settings (OMN-27062, OMN-18925)."""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

INGEST = "node_gateway_batch_ingest_effect"
DECLARED = {
    (INGEST, "tenants"),
    ("node_c15_check_trigger_effect", "probe_url"),
    ("node_c15_check_trigger_effect", "tenant"),
    ("node_c15_check_trigger_effect", "terminal_bootstrap_servers"),
    ("node_c28_check_trigger_effect", "compose_project"),
    ("node_c28_check_trigger_effect", "base_url"),
}


def req(overlay: str, key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_every_row() -> None:
    rows = {(r["overlay_id"], r["key"]) for r in contract()["settable_settings"]}
    assert rows >= DECLARED


@pytest.mark.parametrize(
    ("overlay", "key", "value"),
    [
        (
            "node_c15_check_trigger_effect",
            "probe_url",
            "http://probe.example.invalid/probe",
        ),
        ("node_c15_check_trigger_effect", "tenant", "dev-tenant"),
        (
            "node_c15_check_trigger_effect",
            "terminal_bootstrap_servers",
            "broker.example.invalid:9092,second.example.invalid:9092",
        ),
        ("node_c28_check_trigger_effect", "compose_project", "example-project"),
        ("node_c28_check_trigger_effect", "base_url", "http://runtime.example.invalid"),
    ],
)
async def test_a_probe_value_is_set_and_lands_in_the_record(
    overlay: str, key: str, value: str
) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(overlay, key, value))
    ((_, raw),) = bus.on(result.loaded_topic)
    assert json.loads(raw)["document"][key] == value


@pytest.mark.parametrize(
    ("overlay", "key", "bad"),
    [
        ("node_c15_check_trigger_effect", "probe_url", "not a url"),
        ("node_c15_check_trigger_effect", "tenant", ""),
        ("node_c15_check_trigger_effect", "tenant", 7),
        ("node_c15_check_trigger_effect", "terminal_bootstrap_servers", "two words"),
        ("node_c15_check_trigger_effect", "terminal_bootstrap_servers", ""),
        ("node_c28_check_trigger_effect", "compose_project", "Bad Project"),
        ("node_c28_check_trigger_effect", "base_url", "ftp://x"),
    ],
)
async def test_a_bad_probe_value_is_refused_with_nothing_written(
    overlay: str, key: str, bad: JsonValue
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(overlay, key, bad))
    assert bus.published == []


@pytest.mark.parametrize(
    ("overlay", "key"),
    [
        ("node_c15_check_trigger_effect", "task_type"),
        ("node_c28_check_trigger_effect", "timeout_seconds"),
        (INGEST, "claims"),
    ],
)
async def test_an_undeclared_key_is_still_refused(overlay: str, key: str) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req(overlay, key, "x"))
    assert bus.published == []
