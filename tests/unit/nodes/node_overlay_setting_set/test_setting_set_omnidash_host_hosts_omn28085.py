# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omnidash host node's ``hosts`` list is a declared setting on its overlay (OMN-28085, parent OMN-24239).

With the key undeclared, a set was refused, so a host's ``projection_api_url`` could only change by editing the host's local
overlay file. A first set creates the record; a row with no ``projection_api_url`` is refused.
"""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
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

OVERLAY_ID = "node_omnidash_host_effect"
KEY = "hosts"


def hosts(**row_overrides: JsonValue) -> list[JsonValue]:
    row: dict[str, JsonValue] = {
        "name": "host-a",
        "ssh_target": "host-a",
        "bind_address": "192.0.2.10",
        "port": 18080,
        "scratch_port": 18081,
        "serve_url": "http://host-a.example.test:18080/",
        "repo_url": "https://example.test/org/dashboard.git",
        "build_root": "/example/omnidash-host",
        "node_version": "22.13.0",
        "tools_root": "/example/omnidash-host/tools",
        "node_dist_base": "https://example.test/node-dist",
        "status_path": "/example/omnidash-host/status.json",
        "bus_lane": "dev",
        "projection_api_url": "http://192.0.2.20:33002",
        "projection_tenant_id": "00000000-0000-0000-0000-000000000000",
        "python": "/example/venv/bin/python",
    }
    row.update(row_overrides)
    return [row]


def req(value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": KEY, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_hosts_key() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert keys == [KEY]


async def test_the_first_set_creates_the_record_with_the_projection_address() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(hosts()))
    assert result.setting_path == "hosts"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"]["hosts"][0]["projection_api_url"] == (
        "http://192.0.2.20:33002"
    )


async def test_a_row_with_no_projection_api_url_is_refused_and_nothing_is_published() -> (
    None
):
    handler, bus, _ = build(live={})
    rows = hosts()
    assert isinstance(rows[0], dict)
    del rows[0]["projection_api_url"]
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(rows))
    assert bus.published == []
