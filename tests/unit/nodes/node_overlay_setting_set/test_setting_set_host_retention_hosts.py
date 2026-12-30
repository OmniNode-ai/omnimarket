# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host retention node's ``hosts`` list is a declared setting on its overlay (OMN-27121).

With the key undeclared, a set was refused (``keys declared for this overlay are []``), so a uv cache rule for a cache the overlay
file does not cover could not be written to the settings store. A first set creates the record.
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

OVERLAY_ID = "node_host_retention_effect"
KEY = "hosts"


def hosts() -> list[JsonValue]:
    return [
        {
            "name": "example-host",
            "docker_timeout_seconds": 5,
            "docker_mount_guard": False,
            "uv_caches": [
                {
                    "path": "/example/cache/uv",
                    "uv_binary": "uv",
                    "timeout_seconds": 60,
                    "free_disk": {
                        "min_free_gib": 30,
                        "target_free_gib": 50,
                        "buckets": ["archive-v0", "git-v0/checkouts"],
                        "keep_days": 1,
                    },
                }
            ],
        }
    ]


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


async def test_the_first_set_creates_the_record_with_the_hosts() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(KEY, hosts()))
    assert result.setting_path == "hosts"
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"]["hosts"][0]["name"] == "example-host"
    assert (
        row["document"]["hosts"][0]["uv_caches"][0]["free_disk"]["min_free_gib"] == 30
    )


def measured_hosts(threads: int) -> list[JsonValue]:
    return [
        {
            "name": "example-host",
            "docker_timeout_seconds": 5,
            "docker_mount_guard": False,
            "uv_caches": [
                {
                    "path": "/example/cache/uv",
                    "uv_binary": "uv",
                    "min_gib": 20,
                    "timeout_seconds": 60,
                    "size_walk_threads": threads,
                }
            ],
        }
    ]


async def test_a_size_walk_thread_number_is_written_on_a_uv_cache_row() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(KEY, measured_hosts(4)))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"]["hosts"][0]["uv_caches"][0]["size_walk_threads"] == 4


async def test_a_size_walk_thread_number_of_zero_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, measured_hosts(0)))
    assert bus.published == []


async def test_an_empty_hosts_list_is_refused_and_nothing_is_published() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(KEY, []))
    assert bus.published == []


async def test_a_host_with_no_class_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(
            req(KEY, [{"name": "example-host", "docker_timeout_seconds": 5}])
        )
    assert bus.published == []


async def test_an_undeclared_sibling_key_is_refused() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(req("cold_store", {}))
    assert bus.published == []
