# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``lane_commit_signing`` overlay's ``hosts`` map is a declared setting (OMN-28102).

With the key undeclared, a set was refused (``keys declared for this overlay are []``, recorded in ``RECORDED_REFUSAL``), so the lab
hosts' signing key paths and committer address could only change by an overlay file change, which the settings rule forbids. A first
set creates the record.
"""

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
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    build,
    contract,
)

pytestmark = pytest.mark.unit

OVERLAY_ID = "lane_commit_signing"
KEY = "hosts"
RECORDED_REFUSAL = (
    "lane_commit_signing: 'hosts' is not a declared setting; "
    "the keys declared for this overlay are []"
)
ADDRESS = "1000001+example-account@users.noreply.github.com"


def hosts() -> dict[str, JsonValue]:
    return {
        name: {"key": ".ssh/id_ed25519", "email": ADDRESS}
        for name in ("example-a", "example-b", "example-c", "example-d")
    }


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_hosts_key() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert keys == [KEY]


def test_the_recorded_refusal_names_no_declared_key() -> None:
    assert "the keys declared for this overlay are []" in RECORDED_REFUSAL


async def test_the_first_set_creates_the_record_with_the_four_hosts() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(KEY, hosts()))
    assert result.setting_path == "hosts"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert sorted(row["document"]["hosts"]) == [
        "example-a",
        "example-b",
        "example-c",
        "example-d",
    ]
    assert row["document"]["hosts"]["example-d"]["email"] == ADDRESS


async def test_a_row_with_no_key_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, {"example-a": {"email": ADDRESS}}))
    assert bus.published == []


async def test_an_empty_map_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, {}))
    assert bus.published == []


async def test_an_undeclared_sibling_key_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("signing", {}))
    assert bus.published == []
