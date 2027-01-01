# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings door declares a host's retention archive root and its disk watermark hosts and volumes (OMN-28081)."""

from __future__ import annotations

import json

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import (
    ACTOR,
    LIVE_LOADED_AT,
    build,
    contract,
)

pytestmark = pytest.mark.unit

RETENTION = "node_retention_cleanup"
WATERMARK = "node_lab_disk_watermark_effect"


def req(overlay_id: str, key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay_id, "key": key, "value": value, "actor": ACTOR}
    )


def _host(volumes: list[str]) -> dict[str, JsonValue]:
    return {
        "name": "host-a",
        "scheduler": "systemd-user",
        "reading_file": "$HOME/.local/state/onex/lab-disk-watermark/host-a.json",
        "admission_floor_gb": 10,
        "volumes": [
            {"path": path, "warn_percent": 80, "page_percent": 85} for path in volumes
        ],
    }


def test_the_contract_declares_the_archive_root_and_the_watermark_keys() -> None:
    declared = {
        (row["overlay_id"], row["key"]) for row in contract()["settable_settings"]
    }
    assert (RETENTION, "archive_roots.{host}") in declared
    for key in ("hosts", "reading", "hosts.{name}.volumes"):
        assert (WATERMARK, key) in declared


async def test_an_archive_root_is_set_for_one_host_on_an_empty_store() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(
        req(RETENTION, "archive_roots.host-a", "/volume/archive")
    )
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert row["document"] == {
        "schema_version": 1,
        "archive_roots": {"host-a": "/volume/archive"},
    }


async def test_a_relative_archive_root_is_refused_and_nothing_is_written() -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(req(RETENTION, "archive_roots.host-a", "volume/archive"))
    assert bus.published == []


async def test_the_watermark_hosts_then_one_hosts_volumes_are_set() -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(req(WATERMARK, "hosts", [_host(["/", "/data"])]))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    assert [v["path"] for v in row["document"]["hosts"][0]["volumes"]] == ["/", "/data"]


async def test_one_hosts_volumes_are_replaced_and_its_other_rows_kept() -> None:
    document: dict[str, JsonValue] = {"hosts": [_host(["/", "/data"])]}
    record = ModelOverlayStoreRecord(
        overlay_id=WATERMARK,
        digest=document_digest(document),
        document=document,
        source_ref=f"{WATERMARK}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    handler, bus, _ = build({WATERMARK: record})
    volumes: JsonValue = [
        {"path": path, "warn_percent": 80, "page_percent": 85}
        for path in ("/", "/data", "/volume")
    ]
    result = await handler.handle(req(WATERMARK, "hosts.host-a.volumes", volumes))
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    host = row["document"]["hosts"][0]
    assert [v["path"] for v in host["volumes"]] == ["/", "/data", "/volume"]
    assert host["admission_floor_gb"] == 10


async def test_one_hosts_failing_volumes_are_declared_and_its_volumes_kept() -> None:
    document: dict[str, JsonValue] = {"hosts": [_host(["/", "/data"])]}
    record = ModelOverlayStoreRecord(
        overlay_id=WATERMARK,
        digest=document_digest(document),
        document=document,
        source_ref=f"{WATERMARK}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")
    handler, bus, _ = build({WATERMARK: record})
    result = await handler.handle(
        req(
            WATERMARK,
            "hosts.host-a.failing_volumes",
            [{"path": "/bad", "reason": "read errors"}],
        )
    )
    row = json.loads(bus.on(result.loaded_topic)[-1][1])
    host = row["document"]["hosts"][0]
    assert host["failing_volumes"] == [{"path": "/bad", "reason": "read errors"}]
    assert [v["path"] for v in host["volumes"]] == ["/", "/data"]
