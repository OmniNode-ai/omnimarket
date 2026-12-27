# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Lab host tmp/cache roots are declared settings on the lab_hosts overlay (OMN-27654).

The ``hosts`` list is addressed by each row's name, so the set puts the value on that host's row and on no other, and a
relative path value is refused with nothing written.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import JsonValue

from omnimarket.models.overlay_store import ModelOverlayStoreRecord, document_digest
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingParentMissingError,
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

OVERLAY_ID = "lab_hosts"
MODEL = "omnimarket.models.overlay_keys.model_overlay_documents:ModelLabHostsOverlay"
TMP_ROOT_PATH = "hosts/[name=host-b]/lab_tmp_root"
CACHE_ROOT_PATH = "hosts/[name=host-b]/lab_cache_root"


def hosts_document() -> dict[str, JsonValue]:
    return {
        "registry_root_candidates": ["/srv/lab/registry"],
        "hosts": [
            {"name": "host-a", "target": "host-a", "cap": 12, "cores": 24},
            {"name": "host-b", "target": "host-b", "cap": 7, "cores": 16},
            {"name": "host-c", "target": "host-c"},
        ],
    }


def hosts_record() -> dict[str, Any]:
    document = hosts_document()
    return ModelOverlayStoreRecord(
        overlay_id=OVERLAY_ID,
        digest=document_digest(document),
        document=document,
        source_ref=f"{OVERLAY_ID}@abc123",
        loaded_by="loader",
        loaded_at=LIVE_LOADED_AT,
    ).model_dump(mode="json")


def request(key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": OVERLAY_ID, "key": key, "value": value, "actor": ACTOR}
    )


def test_the_contract_declares_lab_tmp_root_and_lab_cache_root_rows() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if row["overlay_id"] == OVERLAY_ID
        and row["key"] in ("hosts.{name}.lab_tmp_root", "hosts.{name}.lab_cache_root")
    ]
    assert [(r["key"], r["path"], r["document_model"]) for r in rows] == [
        ("hosts.{name}.lab_tmp_root", "hosts/[name={name}]/lab_tmp_root", MODEL),
        ("hosts.{name}.lab_cache_root", "hosts/[name={name}]/lab_cache_root", MODEL),
    ]


async def test_lab_tmp_root_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(
        request("hosts.host-b.lab_tmp_root", "/data/lab-run/runs/.tmp")
    )
    assert result.setting_path == TMP_ROOT_PATH
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"]["hosts"] == [
        {"name": "host-a", "target": "host-a", "cap": 12, "cores": 24},
        {
            "name": "host-b",
            "target": "host-b",
            "cap": 7,
            "cores": 16,
            "lab_tmp_root": "/data/lab-run/runs/.tmp",
        },
        {"name": "host-c", "target": "host-c"},
    ]
    assert record["operator_paths"] == [TMP_ROOT_PATH]


async def test_lab_cache_root_is_set_on_that_hosts_row_only() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    result = await handler.handle(
        request("hosts.host-b.lab_cache_root", "/data/lab-run/cache")
    )
    assert result.setting_path == CACHE_ROOT_PATH
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"]["hosts"][1]["lab_cache_root"] == "/data/lab-run/cache"
    assert record["operator_paths"] == [CACHE_ROOT_PATH]


async def test_lab_tmp_root_can_be_set_on_a_host_that_declares_no_extra_fields() -> (
    None
):
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    await handler.handle(
        request("hosts.host-c.lab_tmp_root", "/data/lab-run/runs/.tmp")
    )
    stored = [json.loads(v) for _topic, _key, v in bus.published]
    record = next(row for row in stored if row.get("overlay_id") == OVERLAY_ID)
    assert record["document"]["hosts"][2]["lab_tmp_root"] == "/data/lab-run/runs/.tmp"


@pytest.mark.parametrize("value", ["tmp", "./relative", "../escape", ""])
async def test_a_relative_lab_tmp_root_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.lab_tmp_root", value))
    assert bus.published == []


@pytest.mark.parametrize("value", ["tmp", "./relative", "../escape", ""])
async def test_a_relative_lab_cache_root_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.lab_cache_root", value))
    assert bus.published == []


@pytest.mark.parametrize("value", [42, True, ["/data"], 3.14])
async def test_a_non_string_lab_tmp_root_is_refused_and_nothing_is_written(
    value: JsonValue,
) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingValueInvalidError, match="hosts"):
        await handler.handle(request("hosts.host-b.lab_tmp_root", value))
    assert bus.published == []


async def test_a_host_the_table_does_not_hold_is_refused_and_not_added() -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingParentMissingError):
        await handler.handle(
            request("hosts.host-z.lab_tmp_root", "/data/lab-run/runs/.tmp")
        )
    assert bus.published == []


@pytest.mark.parametrize(
    "key",
    ["hosts.host-b.target", "hosts.host-b.unit_slots", "unit_needs"],
)
async def test_another_key_of_the_host_table_is_still_refused(key: str) -> None:
    handler, bus, _ = build({OVERLAY_ID: hosts_record()})
    with pytest.raises(SettingNotDeclaredError):
        await handler.handle(request(key, "/data/lab-run/runs/.tmp"))
    assert bus.published == []
