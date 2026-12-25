# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host installer net units node's ``lab_fallback_dns_hosts`` list is a declared setting on its overlay.

With the key undeclared, a set was refused (``keys declared for this overlay are []``), so a lab fallback DNS rule could not be written
to the settings store. A first set creates the record.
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

OVERLAY_ID = "node_host_installer_net_units"
KEY = "lab_fallback_dns_hosts"


def hosts() -> list[JsonValue]:
    return [
        {"name": "host-a", "servers": ["1.1.1.1", "8.8.8.8"]},
        {"name": "host-b", "servers": ["1.1.1.1", "8.8.8.8"]},
        {"name": "host-c", "servers": ["1.1.1.1", "8.8.8.8"]},
    ]


def req(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_the_lab_fallback_dns_hosts_key() -> None:
    keys = [
        row["key"]
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
    ]
    assert keys == [KEY, "units.{name}"]


async def test_the_first_set_creates_the_record_with_the_hosts() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(KEY, hosts()))
    assert result.setting_path == "lab_fallback_dns_hosts"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    names = [host["name"] for host in row["document"]["lab_fallback_dns_hosts"]]
    assert names == ["host-a", "host-b", "host-c"]
    assert row["document"]["lab_fallback_dns_hosts"][0]["servers"] == [
        "1.1.1.1",
        "8.8.8.8",
    ]


async def test_an_empty_hosts_list_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, []))
    assert bus.published == []


async def test_a_host_with_no_servers_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, [{"name": "host-a"}]))
    assert bus.published == []


async def test_a_server_that_is_not_an_ipv4_address_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, [{"name": "host-a", "servers": ["dns.example"]}]))
    assert bus.published == []


async def test_duplicate_host_names_are_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            req(
                KEY,
                [
                    {"name": "host-a", "servers": ["1.1.1.1", "8.8.8.8"]},
                    {"name": "host-a", "servers": ["1.0.0.1", "9.9.9.9"]},
                ],
            )
        )
    assert bus.published == []


async def test_an_undeclared_sibling_key_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("other", {}))
    assert bus.published == []
